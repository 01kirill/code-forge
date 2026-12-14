import { useState } from 'react'
import { Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link, useParams } from 'react-router-dom'

import { useLoad, useSession } from './state'
import type { Gradebook } from '../domain/models'
import { Data, Empty, ErrorMessage, PageHeading, useAction } from './ui'

export function GradebookPage() {
  const { api, request } = useSession()
  const { slug = '' } = useParams()
  const { t } = useTranslation()
  const action = useAction()
  const endpoint = `/edu/courses/${slug}/gradebook`
  const [page, setPage] = useState({ slug, offset: 0 })
  const offset = page.slug === slug ? page.offset : 0
  const state = useLoad<Gradebook>(`${slug}:${offset}`, () => api(`${endpoint}?offset=${offset}`))
  return (
    <>
      <Link className="back-link" to={`/teach/courses/${slug}`}>
        {t('Back')}
      </Link>
      <PageHeading title={t('Gradebook')}>
        <button
          className="button"
          disabled={action.busy || !state.data}
          onClick={() =>
            void action.run(async () => {
              const response = await request(`${endpoint}?format=csv`)
              const url = URL.createObjectURL(await response.blob())
              const link = document.createElement('a')
              link.href = url
              link.download = `${slug}.csv`
              link.click()
              window.setTimeout(() => URL.revokeObjectURL(url), 1000)
            })
          }
        >
          <Download size={17} aria-hidden />
          {t('Download CSV')}
        </button>
      </PageHeading>
      <ErrorMessage error={action.error} />
      <Data state={state}>
        {(data) => (
          <>
            {!data.columns.length && <p>{t('No published lessons')}</p>}
            {!data.rows.length ? (
              <Empty>{t('No enrolled students.')}</Empty>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>{t('Participant')}</th>
                      {data.columns.map((column) => (
                        <th key={column.id}>{column.title}</th>
                      ))}
                      <th>{t('Result')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.rows.map((row) => (
                      <tr key={row.id}>
                        <th scope="row">{row.name}</th>
                        {row.cells.map((cell) => (
                          <td key={cell.lesson_id}>
                            {t(
                              {
                                completed: 'Completed',
                                attempted: 'Attempted',
                                unstarted: 'No attempt',
                              }[cell.status],
                            )}
                            <small>
                              {cell.xp} XP{cell.task_xp ? ` + ${cell.task_xp} XP` : ''}
                            </small>
                          </td>
                        ))}
                        <td>{row.percent === null ? '—' : `${row.percent}%`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {(offset > 0 || data.next_offset !== null) && (
              <div className="row">
                <button type="button" disabled={offset === 0}
                  onClick={() => setPage({ slug, offset: Math.max(0, offset - 50) })}
                >
                  {t('Previous page')}
                </button>
                <button type="button" disabled={data.next_offset === null}
                  onClick={() => {
                    if (data.next_offset !== null) setPage({ slug, offset: data.next_offset })
                  }}
                >
                  {t('Next page')}
                </button>
              </div>
            )}
          </>
        )}
      </Data>
    </>
  )
}
