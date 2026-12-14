import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { useContestNotifications, useEducation, useSession } from './state'
import type { LiveEvent } from '../domain/models'
import { ErrorMessage, useAction } from './ui'

import { pageUrl, refreshHistory, type History, type Notification, type Source } from '../application/notification-history'

export function Notifications() {
  const { api, user } = useSession()
  const { t, i18n } = useTranslation()
  const action = useAction()
  const [history, setHistory] = useState<Record<Source, History>>({
    edu: { items: [], more: true },
    contest: { items: [], more: true },
  })
  const historyRef = useRef(history)
  historyRef.current = history
  const [revision, setRevision] = useState(0)
  const generation = useRef(0)
  const [loading, setLoading] = useState(true)
  const [errors, setErrors] = useState<Partial<Record<Source, unknown>>>({})

  useEffect(() => {
    let active = true
    const requestGeneration = generation.current
    setLoading(true)
    void Promise.allSettled(
      (['edu', 'contest'] as const).map((source) => refreshHistory(source, historyRef.current[source], api<Notification[]>)),
    ).then((pages) => {
      if (!active || requestGeneration !== generation.current) return
      const sources = ['edu', 'contest'] as const
      pages.forEach((page, index) => {
        const source = sources[index]
        if (page.status === 'fulfilled') {
          setHistory((old) => ({ ...old, [source]: page.value }))
          setErrors((old) => ({ ...old, [source]: undefined }))
        } else {
          setErrors((old) => ({ ...old, [source]: page.reason }))
        }
      })
      setLoading(false)
    })
    return () => { active = false }
  }, [revision])

  function refresh() {
    generation.current += 1
    setRevision((value) => value + 1)
  }

  function refreshForEvent(source: Source, event?: LiveEvent) {
    if (!event) {
      refresh()
      return
    }
    if (!('notification_id' in event) || typeof event.notification_id !== 'string') return
    const id = source === 'contest' && event.notification_id.startsWith('contest:')
      ? event.notification_id.slice('contest:'.length)
      : event.notification_id
    if (!history[source].items.some((item) => item.id === id)) {
      refresh()
    }
  }

  useEducation((event) => refreshForEvent('edu', event))
  useContestNotifications((event) => refreshForEvent('contest', event))

  function retry() {
    refresh()
  }

  async function more(source: Source) {
    const requestGeneration = generation.current
    const items = await api<Notification[]>(pageUrl(source, history[source].cursor))
    if (requestGeneration !== generation.current) return
    setHistory((old) => ({
      ...old,
      [source]: { items: [...old[source].items, ...items.filter((item) => !old[source].items.some((existing) => existing.id === item.id))], more: items.length === 50, cursor: items.at(-1) ?? old[source].cursor },
    }))
  }

  async function change(source: Source, item: Notification, remove: boolean) {
    await api<void>(`/${source}/notifications/${encodeURIComponent(item.id)}${remove ? '' : '/read'}`, {
      method: remove ? 'DELETE' : 'PATCH',
    })
    refresh()
    setHistory((old) => ({
      ...old,
      [source]: { ...old[source], items: remove ? old[source].items.filter((row) => row.id !== item.id) : old[source].items.map((row) => row.id === item.id ? { ...row, read: true } : row) },
    }))
  }

  const items = (['edu', 'contest'] as const).flatMap((source) =>
    history[source].items.map((item) => ({ source, item })),
  ).sort((a, b) => b.item.created_at.localeCompare(a.item.created_at))

  function description(item: Notification) {
    const p = item.payload
    switch (item.type) {
      case 'submission.result': return `${t('Submission result')}: ${p.result?.verdict ?? ''}`
      case 'achievement.unlocked': return `${t('Achievement')}: ${p.title ?? ''}`
      case 'level.up': return `${t('Level')} ${p.level}`
      case 'contest.reward': return `${t('Contest reward')}: ${p.place}, +${p.xp} XP`
      case 'leader_changed': return `${t('New leader')}: ${p.name ?? ''}`
      case 'started': return t('Contest started')
      case 'finished': return t('Contest finished')
      default: return item.type
    }
  }

  return (
    <div className="notification-panel">
      <ErrorMessage error={action.error} />
      {(['edu', 'contest'] as const).map((source) => errors[source] ? (
        <div key={source}>
          <strong>{source === 'edu' ? t('Education') : t('Contest')}</strong>
          <ErrorMessage error={errors[source]} retry={retry} />
        </div>
      ) : null)}
      {loading && <p>{t('Loading…')}</p>}
      {!loading && !errors.edu && !errors.contest && !items.length && <p>{t('No notifications')}</p>}
      {items.map(({ source, item }) => (
        <article className="notification-item" key={`${source}:${item.id}`}>
          <div><strong>{description(item)}</strong>{!item.read && <span> · {t('Unread')}</span>}</div>
          <small>{source === 'edu' ? t('Education') : t('Contest')} · {new Date(item.created_at).toLocaleString(i18n.language, { timeZone: user?.timezone })}</small>
          <div>
            {!item.read && <button type="button" className="text-button" disabled={action.busy} onClick={() => void action.run(() => change(source, item, false))}>{t('Mark notification as read')}</button>}
            <button type="button" className="text-button" disabled={action.busy} onClick={() => void action.run(() => change(source, item, true))}>{t('Delete')}</button>
          </div>
        </article>
      ))}
      {!loading && (['edu', 'contest'] as const).map((source) => !errors[source] && history[source].more && (
        <button key={source} type="button" disabled={action.busy || loading} onClick={() => void action.run(() => more(source))}>
          {t('Load more')} ({source === 'edu' ? t('Education') : t('Contest')})
        </button>
      ))}
    </div>
  )
}
