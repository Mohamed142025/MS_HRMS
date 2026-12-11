<template>
	<!-- Today on the home screen's dark header: hours worked, the shift's progress and the
	     check-in / check-out button. -->
	<section class="rounded-[24px] border border-brand-mint/[.22] bg-brand-sand/[.06] p-4" :aria-label="__('Today')">
		<div class="flex items-center justify-between gap-2">
			<span class="ms-chip bg-brand-mint/[.12] text-brand-mint">
				<span class="h-[7px] w-[7px] rounded-full bg-brand-mint" :class="state === 'in' && 'animate-pulse'" />
				{{ stateLabel }}
			</span>
			<span
				v-if="settings.data?.allow_geolocation_tracking"
				class="inline-flex items-center gap-1 text-[12.5px] text-brand-sand/70"
			>
				<AppIcon name="pin" :size="15" />
				{{ __("Location is recorded") }}
			</span>
		</div>

		<div class="mt-3.5 flex items-end justify-between gap-3">
			<div>
				<div class="text-[12.5px] text-brand-sand/70">{{ __("Hours worked today") }}</div>
				<span dir="ltr" class="ms-num inline-block text-[42px] font-bold leading-tight">{{ elapsed }}</span>
			</div>
			<div v-if="firstIn" class="pb-1.5 text-end">
				<div class="text-[12.5px] text-brand-sand/70">{{ __("Checked in") }}</div>
				<div class="text-[17px] font-semibold">{{ clock(firstIn) }}</div>
			</div>
		</div>

		<div v-if="shiftWindow" class="mt-3.5">
			<div class="h-2 overflow-hidden rounded-full bg-brand-sand/[.12]">
				<div class="h-full rounded-full bg-brand-mint transition-all" :style="{ width: `${shiftProgress}%` }" />
			</div>
			<div class="mt-1.5 flex justify-between text-xs text-brand-sand/70">
				<span>{{ clock(shiftWindow.start) }}</span>
				<span>{{ shiftNote }}</span>
				<span>{{ clock(shiftWindow.end) }}</span>
			</div>
		</div>

		<button
			v-if="settings.data?.allow_employee_checkin_from_mobile_app"
			type="button"
			class="mt-4 flex h-[54px] w-full items-center justify-center gap-2 rounded-2xl bg-brand-mint text-base font-bold text-brand-roots transition active:scale-[.98] disabled:opacity-60"
			:disabled="checkins.list.loading || !context"
			@click="openConfirm"
		>
			<AppIcon :name="nextAction.action === 'IN' ? 'log-in' : 'log-out'" :size="20" :stroke-width="2" />
			{{ nextAction.label }}
		</button>
		<router-link
			v-if="settings.data?.allow_employee_checkin_from_mobile_app"
			:to="{ name: 'EmployeeCheckinListView' }"
			class="mt-2 flex min-h-[40px] items-center justify-center text-[13px] font-semibold text-brand-sand/70"
		>
			{{ __("View check-in history") }}
		</router-link>
	</section>

	<ion-modal
		v-if="settings.data?.allow_employee_checkin_from_mobile_app"
		:is-open="confirming"
		:initial-breakpoint="1"
		:breakpoints="[0, 1]"
		class="ms-sheet"
		@didDismiss="confirming = false"
	>
		<div class="flex flex-col items-center gap-4 bg-white px-4 pb-[max(24px,env(safe-area-inset-bottom))] pt-6">
			<div class="text-center">
				<div class="ms-caption">{{ dayjs(checkinTimestamp).format("dddd D MMMM") }}</div>
				<div class="ms-num text-[40px] font-bold leading-tight text-brand-ink">
					{{ dayjs(checkinTimestamp).format("h:mm a") }}
				</div>
			</div>

			<template v-if="settings.data?.allow_geolocation_tracking">
				<p
					v-if="locationStatus"
					class="w-full rounded-2xl px-3 py-2.5 text-center text-[13.5px]"
					:class="location === 'failed' ? 'bg-state-danger/[.12] text-state-danger-text' : 'ms-caption'"
				>
					{{ locationStatus }}
				</p>
				<button v-if="location === 'failed'" type="button" class="ms-link" @click="fetchLocation">
					{{ __("Try Again") }}
				</button>
				<div v-if="location === 'found'" class="h-[170px] w-full overflow-hidden rounded-[20px] border border-brand-roots/[.12]">
					<iframe
						width="100%"
						height="170"
						frameborder="0"
						scrolling="no"
						style="border: 0"
						:title="__('Map')"
						:src="`https://maps.google.com/maps?q=${latitude},${longitude}&hl=en&z=15&amp;output=embed`"
					></iframe>
				</div>
			</template>

			<p v-if="context?.device === 'new'" class="ms-caption flex items-center gap-2 text-center">
				<AppIcon name="lock" :size="15" class="shrink-0" />
				{{ __("This phone becomes your registered device for check-in.") }}
			</p>
			<p v-else-if="context?.device === 'other'" class="w-full rounded-2xl px-3 py-2.5 text-center text-[13.5px]" :class="blocked ? 'bg-state-danger/[.12] text-state-danger-text' : 'bg-state-warning/[.12] text-state-warning-text'">
				{{ blocked ? __("This phone is not your registered device for check-in. Ask HR to register it.") : __("This phone is not your registered device: HR will review this check-in.") }}
			</p>

			<button
				type="button"
				class="ms-primary-button"
				:disabled="checkins.insert.loading || blocked || (needsLocation && location !== 'found')"
				@click="submitLog(nextAction.action)"
			>
				{{ __("Confirm {0}", [nextAction.label]) }}
			</button>
		</div>
	</ion-modal>
</template>

<script setup>
import { call, createListResource, toast } from "frappe-ui"
import { computed, inject, ref, onMounted, onBeforeUnmount } from "vue"
import { IonModal } from "@ionic/vue"

import AppIcon from "@/components/ui/AppIcon.vue"
import { settings } from "@/data/settings"
import { device as deviceName } from "@/composables/pushNotifications"
import { deviceId } from "@/utils/deviceId"

const DOCTYPE = "Employee Checkin"

const props = defineProps({
	// The clock the home screen ticks while it is shown (a dayjs object).
	now: { type: Object, required: true },
	// Today's shift: { name, start: "HH:mm", end: "HH:mm", check_out_after: minutes a
	// check-out still counts after the end }.
	shift: { type: Object, default: null },
})
const emit = defineEmits(["logged"])

const socket = inject("$socket")
const employee = inject("$employee")
const dayjs = inject("$dayjs")
const __ = inject("$translate")

const confirming = ref(false)
const checkinTimestamp = ref(null)
const latitude = ref(0)
const longitude = ref(0)
const locationStatus = ref("")
// Where the phone is, when HR Settings records it: "locating", "found" or "failed" (the
// site refuses a check-in without it, so confirming waits for it).
const location = ref("")
const needsLocation = computed(() => Boolean(settings.data?.allow_geolocation_tracking))
// From the site (ms_hrms.checkin_guard): its time, and whether this phone may check in.
const context = ref(null)
const blocked = computed(() => Boolean(context.value?.blocked))

const checkins = createListResource({
	doctype: DOCTYPE,
	fields: ["name", "employee", "employee_name", "log_type", "time", "device_id"],
	filters: {
		employee: employee.data.name,
	},
	orderBy: "time desc",
})
checkins.reload()

// From the site (get_checkin_context), kept current: its time, and whether the next
// check-in is IN or OUT with the last check-in that decides it. The button and the state
// both go by it, and the site checks in that way whatever this screen sends.
const fetchedAt = ref(dayjs())
async function loadContext() {
	try {
		const data = await call("ms_hrms.checkin_guard.get_checkin_context", { device: deviceId() })
		fetchedAt.value = dayjs()
		context.value = data
		return data
	} catch {
		return null
	}
}
// The site's time now: its time when last asked, moved on with the phone's clock.
const siteNow = computed(() =>
	context.value?.now ? dayjs(context.value.now).add(props.now.diff(fetchedAt.value), "millisecond") : props.now
)

// Only check-ins that have happened: one made ahead (for a permission approved for a later
// day) is not the last one before its time.
const pastLogs = computed(() => (checkins.data || []).filter((log) => !dayjs(log.time).isAfter(siteNow.value)))
const lastLog = computed(() => pastLogs.value[0] || {})

const nextAction = computed(() => {
	return context.value?.next_log_type === "OUT"
		? { action: "OUT", label: __("Check Out") }
		: { action: "IN", label: __("Check In") }
})

const todayLogs = computed(() => pastLogs.value.filter((log) => dayjs(log.time).isSame(siteNow.value, "day")))
const firstIn = computed(() => {
	const ins = todayLogs.value.filter((log) => log.log_type !== "OUT")
	return ins.length ? dayjs(ins[ins.length - 1].time) : null
})

// "in" while checked in, "out" after checking out, "none" before the first check-in of
// the shift: by the same check-in as the button.
const state = computed(() => {
	if (!context.value?.last_log) return "none"
	return context.value.next_log_type === "OUT" ? "in" : "out"
})

// Today's latest check-in, when it is a check-out: the hours stop there, also after the
// shift's check-out window has closed and the site waits for the next shift's check-in.
const todayOut = computed(() => (todayLogs.value[0]?.log_type === "OUT" ? dayjs(todayLogs.value[0].time) : null))

// Checked in today but not out, and the site no longer counts it (its check-out window
// closed): the hours stop where that window closed, not running on until midnight.
const checkOutClosed = computed(() => {
	const last = todayLogs.value[0]
	if (state.value !== "none" || !last || last.log_type === "OUT") return null
	let closed
	if (shiftWindow.value) {
		if (props.shift.check_out_after == null) return null // a site not yet updated
		closed = shiftWindow.value.end.add(props.shift.check_out_after, "minute")
	} else closed = dayjs(last.time).add(16, "hour") // no shift: as checkin_guard.WITHOUT_SHIFT
	return closed.isBefore(siteNow.value) ? closed : null
})

const stateLabel = computed(() => {
	if (state.value === "none" && todayOut.value) return __("Checked out")
	if (state.value === "none" && lastLog.value?.log_type === "IN")
		return __("No check-out since {0}", [dayjs(lastLog.value.time).format("D MMM")])
	return { in: __("At work now"), out: __("Checked out"), none: __("Not checked in yet") }[state.value]
})

const elapsed = computed(() => {
	if (!firstIn.value) return "0:00:00"
	const end = todayOut.value || checkOutClosed.value || siteNow.value
	const seconds = Math.max(end.diff(firstIn.value, "second"), 0)
	const pad = (value) => String(value).padStart(2, "0")
	return `${Math.floor(seconds / 3600)}:${pad(Math.floor((seconds % 3600) / 60))}:${pad(seconds % 60)}`
})

const shiftWindow = computed(() => {
	if (!props.shift) return null
	const at = (time) => dayjs(`${dayjs().format("YYYY-MM-DD")} ${time}`)
	let end = at(props.shift.end)
	const start = at(props.shift.start)
	if (!end.isAfter(start)) end = end.add(1, "day")
	return { start, end }
})

const shiftProgress = computed(() => {
	const { start, end } = shiftWindow.value
	const share = props.now.diff(start) / end.diff(start)
	return Math.round(Math.min(Math.max(share, 0), 1) * 100)
})

const shiftNote = computed(() => {
	const { start, end } = shiftWindow.value
	if (props.now.isBefore(start)) return __("Shift starts at {0}", [clock(start)])
	if (props.now.isAfter(end)) return __("Shift ended")
	const minutes = end.diff(props.now, "minute")
	return __("{0} h {1} m left", [Math.floor(minutes / 60), minutes % 60])
})

const clock = (moment) => moment.format("h:mm a")

function handleLocationSuccess(position) {
	latitude.value = position.coords.latitude
	longitude.value = position.coords.longitude
	location.value = "found"
	locationStatus.value = __("Location found, within {0} m", [Math.round(position.coords.accuracy || 0)])
}

function handleLocationError(error) {
	location.value = "failed"
	locationStatus.value =
		error?.code === 1
			? __("Location is not allowed for the app. Allow it in your phone's settings for this app (or the browser), then try again.")
			: __("Your location could not be found. Turn on your phone's location and try again.")
}

const fetchLocation = () => {
	latitude.value = longitude.value = 0
	if (!navigator.geolocation) {
		location.value = "failed"
		locationStatus.value = __("Geolocation is not supported by your current browser")
	} else {
		location.value = "locating"
		locationStatus.value = __("Finding your location...")
		navigator.geolocation.getCurrentPosition(handleLocationSuccess, handleLocationError, {
			enableHighAccuracy: true,
			timeout: 20000,
			maximumAge: 0,
		})
	}
}

function openConfirm() {
	checkinTimestamp.value = siteNow.value.format("YYYY-MM-DD HH:mm:ss")
	// The check-in is at the site's time; shown here as it is. Asked again, as whether
	// this phone may check in, or the direction, may have changed.
	loadContext().then((data) => {
		if (data) checkinTimestamp.value = dayjs(data.now).format("YYYY-MM-DD HH:mm:ss")
	})

	if (settings.data?.allow_geolocation_tracking) {
		fetchLocation()
	}
	confirming.value = true
}

const submitLog = (logType) => {
	const actionLabel = logType === "IN" ? __("Check-in") : __("Check-out")

	checkins.insert.submit(
		{
			employee: employee.data.name,
			log_type: logType,
			time: checkinTimestamp.value,
			latitude: latitude.value,
			longitude: longitude.value,
			custom_app_device: deviceId(),
			custom_app_device_name: deviceName(),
		},
		{
			onSuccess() {
				confirming.value = false
				loadContext()
				emit("logged")
				toast({
					title: __("Success"),
					text: __("{0} successful!", [actionLabel]),
					icon: "check-circle",
					position: "bottom-center",
					iconClasses: "text-green-500",
				})
			},
			onError(error) {
				let messages = error.messages || []

				for (const message of messages) {
					toast({
						title: __("Error"),
						text: message || __("{0} failed!", [actionLabel]),
						icon: "alert-circle",
						position: "bottom-center",
						iconClasses: "text-red-500",
					})
				}
			},
		}
	)
}

function onListUpdate(data) {
	if (data.doctype == DOCTYPE) {
		checkins.reload()
		loadContext()
	}
}

// The direction can change with time alone (a shift ending, a permission's time coming).
const CONTEXT_MINUTES = 5
let contextTimer = null

onMounted(() => {
	loadContext()
	contextTimer = setInterval(loadContext, CONTEXT_MINUTES * 60 * 1000)
	socket.emit("doctype_subscribe", DOCTYPE)
	socket.on("list_update", onListUpdate)
})

onBeforeUnmount(() => {
	clearInterval(contextTimer)
	socket.emit("doctype_unsubscribe", DOCTYPE)
	socket.off("list_update", onListUpdate)
})
</script>
