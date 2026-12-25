import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ExternalLink, MessageSquare } from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { useLibrary } from '@/hooks/useLibrary'
import { useThreads } from '@/hooks/useThreads'
import type { Filing, FilingStatus } from '@/lib/library'

const STATUS: Record<FilingStatus, { label: string; variant: 'secondary' | 'outline'; hint: string }> = {
    ready: { label: 'Ready', variant: 'secondary', hint: 'Full search is ready' },
    adding: {
        label: 'Ready, improving',
        variant: 'outline',
        hint: 'You can ask now. Search by meaning is still being added.',
    },
    not_loaded: { label: 'Not loaded', variant: 'outline', hint: 'Not available for questions yet' },
}

function FilingRow({ filing, onAsk, disabled }: {
    filing: Filing
    onAsk: () => void
    disabled: boolean
}) {
    const status = STATUS[filing.status]
    const usable = filing.status !== 'not_loaded'

    return (
        <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5">
            <span className="w-20 text-sm font-medium tabular-nums">FY {filing.fiscalYear}</span>
            <Badge
                variant={status.variant}
                title={status.hint}
                className={usable ? undefined : 'text-muted-foreground'}
            >
                {status.label}
            </Badge>
            <div className="ml-auto flex items-center gap-1">
                {usable ? (
                    <Button variant="ghost" size="sm" onClick={onAsk} disabled={disabled}>
                        <MessageSquare className="size-3.5" />
                        Ask about this
                    </Button>
                ) : null}
                <Button variant="ghost" size="sm" asChild>
                    <a
                        href={filing.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                        aria-label={`Open the ${filing.companyName} fiscal ${filing.fiscalYear} ${filing.form} on SEC.gov`}
                    >
                        <ExternalLink className="size-3.5" />
                        SEC.gov
                    </a>
                </Button>
            </div>
        </li>
    )
}

export function LibraryPage() {
    const navigate = useNavigate()
    const { companies, failed, retry } = useLibrary()
    const { createNewThread } = useThreads()
    const [isStarting, setIsStarting] = useState(false)

    async function ask(filing: Filing) {
        if (isStarting) return
        setIsStarting(true)
        try {
            const id = await createNewThread()
            const name = filing.companyName.replace(/(\.com)?,? (Inc\.?|Corporation)$/, '')
            navigate(`/chats/${id}`, {
                state: {
                    documentIds: [filing.id],
                    initialPrompt: `What were ${name}'s main sources of revenue in fiscal ${filing.fiscalYear}, and how did they change?`,
                },
            })
        } catch {
            toast.error('Could not start a chat. Please try again.')
            setIsStarting(false)
        }
    }

    return (
        <div className="min-h-0 flex-1 overflow-y-auto">
            <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-8">
                <div className="space-y-1.5">
                    <h1 className="text-2xl font-semibold tracking-tight">Library</h1>
                    <p className="text-sm text-muted-foreground">
                        Annual reports (10-K) you can ask about. Every answer comes from these filings.
                    </p>
                </div>

                {failed ? (
                    <div className="space-y-3 rounded-xl border p-4" role="alert">
                        <p className="text-sm">The library could not be loaded.</p>
                        <Button variant="outline" size="sm" onClick={retry}>
                            Try again
                        </Button>
                    </div>
                ) : null}

                {!failed && companies === null ? (
                    <div className="space-y-4" aria-label="Loading library">
                        <Skeleton className="h-48 w-full rounded-xl" />
                        <Skeleton className="h-48 w-full rounded-xl" />
                    </div>
                ) : null}

                {companies?.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No filings have been added yet.</p>
                ) : null}

                {companies?.map((company) => (
                    <section key={company.ticker} className="overflow-hidden rounded-xl border">
                        <header className="flex items-baseline gap-2 border-b bg-muted/40 px-4 py-3">
                            <h2 className="text-sm font-semibold">{company.companyName}</h2>
                            <span className="text-xs text-muted-foreground">{company.ticker}</span>
                        </header>
                        <ul className="divide-y">
                            {company.filings.map((filing) => (
                                <FilingRow
                                    key={filing.id}
                                    filing={filing}
                                    disabled={isStarting}
                                    onAsk={() => void ask(filing)}
                                />
                            ))}
                        </ul>
                    </section>
                ))}
            </div>
        </div>
    )
}
