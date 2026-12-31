# Twiggy Genie Web (`apps/web`)

Next.js (App Router) + TypeScript (strict) + Tailwind CSS frontend for Twiggy Genie.

## Prerequisites

- Node.js 20+ (verified locally with Node 24)
- npm 10+
- Running Twiggy Genie FastAPI backend (for future API-backed phases)

## Setup

```powershell
cd apps\web
npm install
Copy-Item .env.example .env.local
```

Edit `.env.local` with local values (never commit `.env.local`):

- `BACKEND_API_URL` — FastAPI origin (default `http://127.0.0.1:8000`, server-only).
- `SESSION_COOKIE_SECRET` — random secret of at least 32 characters used for AES-256-GCM encryption of the `HttpOnly` session cookie (server-only).
  Generate with:
  ```powershell
  node -e "console.log(require('crypto').randomBytes(32).toString('base64url'))"
  ```
- `APP_ORIGIN` — optional explicit origin used for CSRF `Origin` validation on state-changing BFF requests (e.g. `http://localhost:3000`).

> Never prefix `BACKEND_API_URL` or `SESSION_COOKIE_SECRET` with `NEXT_PUBLIC_`.

## Scripts

```powershell
npm run dev        # Start local development server (http://localhost:3000)
npm run typecheck  # TypeScript strict check (tsc --noEmit)
npm run lint       # ESLint check
npm run build      # Production build
npm run start      # Serve production build locally
```
