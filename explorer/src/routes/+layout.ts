// Keep normal Node rendering; the packaged local client is a browser-only SPA.
export const ssr = import.meta.env.VITE_TAS_LOCAL_BUILD !== '1';
