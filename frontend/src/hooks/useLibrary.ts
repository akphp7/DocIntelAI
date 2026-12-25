import { useCallback, useEffect, useState } from 'react'

import { getLibrary, type CompanyFilings } from '@/lib/library'

export function useLibrary() {
    const [companies, setCompanies] = useState<CompanyFilings[] | null>(null)
    const [failed, setFailed] = useState(false)
    const [attempt, setAttempt] = useState(0)

    useEffect(() => {
        let mounted = true
        getLibrary().then(
            (result) => {
                if (mounted) setCompanies(result)
            },
            () => {
                if (mounted) setFailed(true)
            },
        )
        return () => {
            mounted = false
        }
    }, [attempt])

    const retry = useCallback(() => {
        setFailed(false)
        setAttempt((current) => current + 1)
    }, [])

    return { companies, failed, retry }
}
