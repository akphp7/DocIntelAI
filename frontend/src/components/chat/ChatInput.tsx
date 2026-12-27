import { useState, type ReactNode } from 'react'
import type { ChatStatus } from 'ai'
import { ArrowUp, Loader2, Square } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
    PromptInput,
    PromptInputAction,
    PromptInputActions,
    PromptInputTextarea,
} from '@/components/ui/prompt-input'

type ChatInputProps = {
    status: ChatStatus
    /** Return false to keep the text in the box, for example until a new chat is ready. */
    onSend: (text: string) => void | false
    onStop?: () => void
    scopeControl?: ReactNode
}

export function ChatInput({ status, onSend, onStop, scopeControl }: ChatInputProps) {
    const [input, setInput] = useState('')
    const isBusy = status === 'submitted' || status === 'streaming'

    function submit() {
        const text = input.trim()
        if (!text || isBusy) return
        if (onSend(text) !== false) setInput('')
    }

    return (
        <div className="bg-background px-4 pb-4">
            <div className="mx-auto w-full max-w-3xl">
                <PromptInput
                    value={input}
                    onValueChange={setInput}
                    isLoading={isBusy}
                    onSubmit={submit}
                    className="rounded-2xl"
                >
                    <PromptInputTextarea placeholder="Ask about SEC filings…" />
                    <PromptInputActions className="justify-between gap-2 pt-1">
                        <div className="min-w-0">{scopeControl}</div>
                        {isBusy && onStop ? (
                            <PromptInputAction tooltip="Stop">
                                <Button type="button" size="icon" className="rounded-full" onClick={onStop}>
                                    <Square className="size-4 fill-current" />
                                </Button>
                            </PromptInputAction>
                        ) : (
                            <PromptInputAction tooltip="Send">
                                <Button
                                    type="button"
                                    size="icon"
                                    className="rounded-full"
                                    onClick={submit}
                                    disabled={isBusy || input.trim() === ''}
                                    aria-label="Send message"
                                >
                                    {isBusy ? (
                                        <Loader2 className="size-4 animate-spin" />
                                    ) : (
                                        <ArrowUp className="size-4" />
                                    )}
                                </Button>
                            </PromptInputAction>
                        )}
                    </PromptInputActions>
                </PromptInput>
                <p className="mt-2 text-center text-xs text-muted-foreground">
                    Answers are grounded in SEC filings. Verify citations before relying on them.
                </p>
            </div>
        </div>
    )
}
