import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'

import { ChatInput } from '@/components/chat/ChatInput'
import { ScopePicker } from '@/components/chat/ScopePicker'
import { LogoMark } from '@/components/Logo'
import { PromptSuggestion } from '@/components/ui/prompt-suggestion'
import { useLibrary } from '@/hooks/useLibrary'
import { useThreads } from '@/hooks/useThreads'
import { EXAMPLE_QUESTIONS } from '@/lib/suggestions'

export function ChatEmptyPage() {
    const navigate = useNavigate()
    const { createNewThread } = useThreads()
    const { companies } = useLibrary()
    const available = companies
        ?.filter((company) => company.filings.some((filing) => filing.status !== 'not_loaded'))
        .map((company) => company.companyName.replace(/(\.com)?,? (Inc\.?|Corporation)$/, ''))
    const [isStarting, setIsStarting] = useState(false)
    const [isSlow, setIsSlow] = useState(false)
    const [scope, setScope] = useState<string[]>([])

    useEffect(() => {
        if (!isStarting) return
        const timer = window.setTimeout(() => setIsSlow(true), 3000)
        return () => {
            window.clearTimeout(timer)
            setIsSlow(false)
        }
    }, [isStarting])

    async function startConversation(prompt: string) {
        if (isStarting) return
        setIsStarting(true)
        try {
            const id = await createNewThread()
            navigate(`/chats/${id}`, { state: { initialPrompt: prompt, documentIds: scope } })
        } catch {
            toast.error('Could not start a chat. Please try again.')
        } finally {
            setIsStarting(false)
        }
    }

    return (
        <div className="flex min-h-0 flex-1 flex-col">
            <div className="flex min-h-0 flex-1 flex-col items-center gap-8 overflow-y-auto p-6 *:shrink-0 before:m-auto before:content-[''] after:m-auto after:content-['']">
                <div className="flex flex-col items-center gap-4 text-center">
                    <LogoMark className="size-12" />
                    <div className="space-y-1.5">
                        <h1 className="text-2xl font-semibold tracking-tight text-foreground">
                            How can I help with your filings?
                        </h1>
                        <p className="max-w-md text-sm text-muted-foreground">
                            Ask a question about SEC filings. Every answer is grounded in source documents
                            with verifiable citations.
                        </p>
                        {available && available.length > 0 ? (
                            <p className="max-w-md text-sm text-muted-foreground">
                                Available: {available.join(', ')}.{' '}
                                <Link to="/library" className="text-foreground underline underline-offset-4">
                                    See all filings
                                </Link>
                            </p>
                        ) : null}
                    </div>
                </div>

                <div className="grid w-full max-w-xl gap-2 sm:grid-cols-2">
                    {EXAMPLE_QUESTIONS.map((question) => (
                        <PromptSuggestion
                            key={question}
                            variant="outline"
                            size="default"
                            className="h-auto justify-start rounded-xl px-4 py-3 text-left text-sm font-normal whitespace-normal"
                            disabled={isStarting}
                            onClick={() => void startConversation(question)}
                        >
                            {question}
                        </PromptSuggestion>
                    ))}
                </div>
            </div>

            {isSlow ? (
                <p className="px-4 pb-2 text-center text-sm text-muted-foreground" role="status">
                    Starting your chat. The server may need up to a minute to wake up.
                </p>
            ) : null}
            <ChatInput
                status={isStarting ? 'submitted' : 'ready'}
                onSend={(text) => {
                    void startConversation(text)
                    return false
                }}
                scopeControl={<ScopePicker selected={scope} onChange={setScope} />}
            />
        </div>
    )
}
