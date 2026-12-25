import { useState } from 'react'
import { Files } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
    Sheet,
    SheetContent,
    SheetDescription,
    SheetFooter,
    SheetHeader,
    SheetTitle,
    SheetTrigger,
} from '@/components/ui/sheet'
import { useLibrary } from '@/hooks/useLibrary'
import type { CompanyFilings } from '@/lib/library'

type ScopePickerProps = {
    /** Chosen document ids. Empty means every filing. */
    selected: string[]
    onChange: (ids: string[]) => void
}

function CompanyGroup({ company, chosen, onToggle }: {
    company: CompanyFilings
    chosen: Set<string>
    onToggle: (ids: string[], on: boolean) => void
}) {
    const ids = company.filings.map((filing) => filing.id)
    const count = ids.filter((id) => chosen.has(id)).length

    return (
        <fieldset className="space-y-2 rounded-xl border p-3">
            <legend className="sr-only">{company.companyName}</legend>
            <label className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
                <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={count === ids.length}
                    ref={(input) => {
                        if (input) input.indeterminate = count > 0 && count < ids.length
                    }}
                    onChange={(event) => onToggle(ids, event.target.checked)}
                />
                {company.companyName}
            </label>
            <div className="flex flex-wrap gap-x-4 gap-y-2 pl-6.5">
                {company.filings.map((filing) => (
                    <label
                        key={filing.id}
                        className="flex cursor-pointer items-center gap-1.5 text-sm tabular-nums"
                    >
                        <input
                            type="checkbox"
                            className="size-4 accent-primary"
                            aria-label={`${company.companyName} fiscal ${filing.fiscalYear}`}
                            checked={chosen.has(filing.id)}
                            onChange={(event) => onToggle([filing.id], event.target.checked)}
                        />
                        {filing.fiscalYear}
                    </label>
                ))}
            </div>
        </fieldset>
    )
}

export function ScopePicker({ selected, onChange }: ScopePickerProps) {
    const [open, setOpen] = useState(false)
    const [draft, setDraft] = useState<Set<string>>(new Set())
    const { companies, failed, retry } = useLibrary()

    const usable = (companies ?? [])
        .map((company) => ({
            ...company,
            filings: company.filings.filter((filing) => filing.status !== 'not_loaded'),
        }))
        .filter((company) => company.filings.length > 0)
    const total = usable.reduce((sum, company) => sum + company.filings.length, 0)

    const label =
        selected.length > 0
            ? `${selected.length} ${selected.length === 1 ? 'filing' : 'filings'} selected`
            : total > 0
                ? `All ${total} filings`
                : 'All filings'

    function toggle(ids: string[], on: boolean) {
        setDraft((current) => {
            const next = new Set(current)
            for (const id of ids) {
                if (on) next.add(id)
                else next.delete(id)
            }
            return next
        })
    }

    function apply() {
        // Everything ticked is the same as no limit.
        onChange(draft.size === total ? [] : [...draft])
        setOpen(false)
    }

    return (
        <Sheet
            open={open}
            onOpenChange={(next) => {
                if (next) setDraft(new Set(selected))
                setOpen(next)
            }}
        >
            <SheetTrigger asChild>
                <Button
                    type="button"
                    variant={selected.length > 0 ? 'secondary' : 'ghost'}
                    size="sm"
                    className="max-w-full gap-1.5"
                    aria-label={`Choose documents to search. Now: ${label}`}
                >
                    <Files className="size-3.5" />
                    <span className="truncate">{label}</span>
                </Button>
            </SheetTrigger>
            <SheetContent className="w-full gap-0 sm:max-w-md">
                <SheetHeader className="border-b">
                    <SheetTitle>Choose documents</SheetTitle>
                    <SheetDescription>
                        Answers will come only from the filings you tick. Tick none to search all of them.
                    </SheetDescription>
                </SheetHeader>
                <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
                    {failed ? (
                        <div className="space-y-3" role="alert">
                            <p className="text-sm">The list of filings could not be loaded.</p>
                            <Button variant="outline" size="sm" onClick={retry}>
                                Try again
                            </Button>
                        </div>
                    ) : companies === null ? (
                        <p className="text-sm text-muted-foreground">Loading filings…</p>
                    ) : (
                        usable.map((company) => (
                            <CompanyGroup
                                key={company.ticker}
                                company={company}
                                chosen={draft}
                                onToggle={toggle}
                            />
                        ))
                    )}
                </div>
                <SheetFooter className="flex-row border-t">
                    <Button
                        variant="outline"
                        className="flex-1"
                        disabled={draft.size === 0}
                        onClick={() => setDraft(new Set())}
                    >
                        Clear
                    </Button>
                    <Button className="flex-1" onClick={apply} disabled={companies === null}>
                        {draft.size === 0 || draft.size === total
                            ? 'Search all filings'
                            : `Search ${draft.size} ${draft.size === 1 ? 'filing' : 'filings'}`}
                    </Button>
                </SheetFooter>
            </SheetContent>
        </Sheet>
    )
}
