import { api } from '@/lib/api'

export type FilingStatus = 'ready' | 'adding' | 'not_loaded'

export type Filing = {
    id: string
    ticker: string
    companyName: string
    form: string
    fiscalYear: number
    filingDate: string
    sourceUrl: string
    status: FilingStatus
}

export type CompanyFilings = {
    ticker: string
    companyName: string
    filings: Filing[]
}

export async function getLibrary(): Promise<CompanyFilings[]> {
    const { filings } = await api.get<{ filings: Filing[] }>('/library')
    const companies = new Map<string, CompanyFilings>()
    for (const filing of filings) {
        const company = companies.get(filing.ticker) ?? {
            ticker: filing.ticker,
            companyName: filing.companyName,
            filings: [],
        }
        company.filings.push(filing)
        companies.set(filing.ticker, company)
    }
    return [...companies.values()]
}
