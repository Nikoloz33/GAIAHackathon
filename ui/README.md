# Mandati UI

React + Vite + TypeScript. Georgian-first demo interface:

- `/` demo split screen: spender chat, approver phone, live audit chain
- `/spender`, `/phone`: the two views on their own (for two screens)
- `/sponsor`: budgets, rules, purchases, ledger CSV

The browser only talks to our own backends through the Vite proxy (`/api/agent`, `/api/control`,
`/api/notifier`, `/api/merchants`); it never calls the bank API. The only bank page it shows is the
**mock** tPay checkout page, inside the approver phone.

Identity is a **mock**: the `X-Demo-Member` header picks the demo user.

```
npm ci
npm run dev      # http://localhost:5173 (start the services first: uv run python -m scripts.dev up)
npm run build
```
