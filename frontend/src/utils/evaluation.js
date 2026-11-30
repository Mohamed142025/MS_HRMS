// An evaluation's numbers as they were worked out, to the two decimals they are kept
// with: 79.8, not 80. Rounding to them only removes the noise of subtracting decimals.
export const exact = (value) => Number((Number(value) || 0).toFixed(2))
