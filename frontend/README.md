# vibeobservatory web UI

React + TypeScript + Vite + React Flow single-page app served by the `vibeobservatory` Python package.

```bash
npm ci
npm run build     # type check + production build into dist/ (relative URLs, works under a sub-path)
npx oxlint        # lint
npm run dev       # dev server; see vite.config.ts for the API proxy
```

- `src/locales/en.ts` defines every UI string; `es.ts` is typed from it, so a missing key is a compile error.
- The API emits stable English ids; labels live only in the locales.
