import nodeAdapter from '@sveltejs/adapter-node';
import staticAdapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

// The local Python application serves the client and API from one origin.
// The existing Node adapter remains available for development/deployments.
const local = process.env.IAS_LOCAL_BUILD === '1';
export default {
  preprocess: vitePreprocess(),
  kit: {
    adapter: local
      ? staticAdapter({ pages: 'site', assets: 'site', fallback: 'index.html' })
      : nodeAdapter(),
    ...(local ? { prerender: { entries: [] } } : {})
  }
};
