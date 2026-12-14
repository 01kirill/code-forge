export type Source = 'edu' | 'contest'
export type Notification = {
  id: string
  type: string
  payload: { title?: string; level?: number; xp?: number; place?: number; name?: string; result?: { verdict: string } }
  created_at: string
  read: boolean
}
export type History = { items: Notification[]; more: boolean; cursor?: Notification }

export function pageUrl(source: Source, cursor?: Notification) {
  if (!cursor) return `/${source}/notifications`
  const query = source === 'edu'
    ? new URLSearchParams({ before_time: cursor.created_at, before_id: cursor.id })
    : new URLSearchParams({ before: cursor.id })
  return `/${source}/notifications?${query}`
}

// Refetch the entire loaded range: overlap alone cannot reveal deletions or a
// transaction that committed late inside an already loaded page.
function atOrBefore(source: Source, item: Notification, boundary: Notification): boolean {
  if (source === 'contest') return BigInt(item.id) <= BigInt(boundary.id)
  const time = Date.parse(item.created_at) - Date.parse(boundary.created_at)
  return time < 0 || (time === 0 && item.id <= boundary.id)
}

export async function refreshHistory(source: Source, previous: History, fetchPage: (url: string) => Promise<Notification[]>): Promise<History> {
  const items: Notification[] = []
  const seen = new Set<string>()
  let page: Notification[]
  let cursor: Notification | undefined
  do {
    page = await fetchPage(pageUrl(source, cursor))
    for (const item of page) {
      if (!seen.has(item.id)) {
        seen.add(item.id)
        items.push(item)
      }
    }
    const next = page.at(-1)
    if (next && cursor && next.id === cursor.id) throw new Error('Notification cursor did not advance')
    cursor = next ?? cursor
  } while (previous.cursor && page.length === 50 && cursor && !atOrBefore(source, cursor, previous.cursor))
  return { items, more: page.length === 50, cursor }
}
