const DATE_FMT = new Intl.DateTimeFormat('fr-FR', {
  weekday: 'long',
  day: 'numeric',
  month: 'long',
})

/** « 2026-12-05 » → « Samedi 5 décembre » */
export function formatDay(day: string): string {
  const text = DATE_FMT.format(new Date(`${day}T12:00:00`))
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** Lendemain d'une date AAAA-MM-JJ (ou aujourd'hui si absente). */
export function nextDay(day: string | undefined): string {
  const base = day ? new Date(`${day}T12:00:00`) : new Date()
  return new Date(base.getTime() + (day ? 86_400_000 : 0)).toISOString().slice(0, 10)
}

/** Place d'un match, courte : « Sam. 10:00 · Terrain 1 ». */
export function describePlace(
  t: {
    slots: { id: string; day: string; start: string }[]
    fields: { id: string; name: string }[]
  },
  slotId: string,
  fieldId: string,
): string {
  const s = t.slots.find((x) => x.id === slotId)
  const f = t.fields.find((x) => x.id === fieldId)
  return `${s ? `${formatDay(s.day).split(' ')[0].slice(0, 3)}. ${s.start.slice(0, 5)}` : slotId} · ${f?.name ?? fieldId}`
}
