// This phone's id for check-ins (ms_hrms.checkin_guard): random, made once and kept by the
// app, so the site knows the phone an employee checks in from. A new id is a new phone, which
// HR registers by resetting the employee's device.
//
// The id is kept in three places and restored from whichever still has it: localStorage,
// IndexedDB and a first-party cookie. Some Android phones clear part of a site's data (a
// cleaner app, the browser evicting storage when the phone is short of space; eviction takes
// localStorage and IndexedDB but not cookies), and with localStorage alone the same phone
// came back with a new id every few days and was locked out. Clearing all of the site's data
// still makes a new id, as before.
const KEY = "ms_hrms:device_id"
const COOKIE = "ms_hrms_device"
const DB = "ms_hrms"
const STORE = "kv"

let current = ""

function newId() {
	return crypto.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`
}

function readLocal() {
	try {
		return localStorage.getItem(KEY) || ""
	} catch {
		return ""
	}
}

function writeLocal(id) {
	try {
		localStorage.setItem(KEY, id)
	} catch {
		// Storage off (private mode): the cookie and IndexedDB still keep it.
	}
}

function readCookie() {
	const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]*)`))
	return match ? decodeURIComponent(match[1]) : ""
}

function writeCookie(id) {
	const secure = location.protocol === "https:" ? "; Secure" : ""
	document.cookie = `${COOKIE}=${encodeURIComponent(id)}; Max-Age=315360000; Path=/; SameSite=Lax${secure}`
}

// A one-store key/value IndexedDB; every call gives up quietly where IndexedDB is missing.
function openDb() {
	return new Promise((resolve, reject) => {
		const request = indexedDB.open(DB, 1)
		request.onupgradeneeded = () => request.result.createObjectStore(STORE)
		request.onsuccess = () => resolve(request.result)
		request.onerror = () => reject(request.error)
	})
}

async function readDb() {
	try {
		const db = await openDb()
		return await new Promise((resolve) => {
			const request = db.transaction(STORE, "readonly").objectStore(STORE).get(KEY)
			request.onsuccess = () => resolve(typeof request.result === "string" ? request.result : "")
			request.onerror = () => resolve("")
		})
	} catch {
		return ""
	}
}

async function writeDb(id) {
	try {
		const db = await openDb()
		db.transaction(STORE, "readwrite").objectStore(STORE).put(id, KEY)
	} catch {
		// No IndexedDB: localStorage and the cookie still keep it.
	}
}

function keep(id) {
	writeLocal(id)
	writeCookie(id)
	writeDb(id)
}

// Once, when the app starts and before anything asks for the id: finds the id in whichever
// store still has it and writes it back to the others. Also asks the browser to keep the
// site's data under storage pressure. IndexedDB gets a second at most.
export async function primeDeviceId() {
	navigator.storage?.persist?.().catch(() => {})
	const fromDb = await Promise.race([readDb(), new Promise((resolve) => setTimeout(() => resolve(""), 1000))])
	current = readLocal() || fromDb || readCookie() || newId()
	keep(current)
	return current
}

export function deviceId() {
	if (!current) {
		// Not primed yet: the stores that answer at once, else a new id.
		current = readLocal() || readCookie() || newId()
		keep(current)
	}
	return current
}
