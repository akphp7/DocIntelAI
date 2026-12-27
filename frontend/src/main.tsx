import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { env } from '@/lib/env'
import './index.css'
import App from './App.tsx'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Toaster } from '@/components/ui/sonner'

// Wake the free backend while the visitor is still signing in.
void fetch(`${env.apiBaseUrl}/health`, { mode: 'no-cors' }).catch(() => undefined)

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <TooltipProvider>
      <App />
      <Toaster position="top-center" richColors />
    </TooltipProvider>
  </StrictMode>,
)
