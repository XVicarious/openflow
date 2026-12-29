"use strict";

const CACHE_PREFIX = "flow-player-pwa-";
const CACHE_NAME = `${CACHE_PREFIX}v3`;
const SCOPE_URL = new URL(self.registration.scope);
const MANIFEST_URL = new URL("manifest.webmanifest", SCOPE_URL).href;
const MANIFEST_PATH = new URL("manifest.webmanifest", SCOPE_URL).pathname;
const API_PREFIX = new URL("api/", SCOPE_URL).pathname;
const ICON_PREFIX = new URL("icons/", SCOPE_URL).pathname;
const FONT_PREFIX = new URL("fonts/", SCOPE_URL).pathname;
const PACK_PREFIX = new URL("packs/", SCOPE_URL).pathname;
const MAX_CACHED_PACKS = 6;

async function cacheResponse(cache, request, response) {
  if (!response.ok || response.status !== 200) return;
  try {
    await cache.put(request, response.clone());
  } catch (error) {
    console.warn("OpenFlow could not cache a response:", error);
  }
}

async function trimPackCache(cache) {
  const keys = (await cache.keys()).filter((request) => new URL(request.url).pathname.startsWith(PACK_PREFIX));
  while (keys.length > MAX_CACHED_PACKS) {
    await cache.delete(keys.shift());
  }
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE_NAME);
    const shellUrls = [
      SCOPE_URL.href,
      new URL("flow_player.html", SCOPE_URL).href,
      MANIFEST_URL,
      new URL("icons/icon-192.png", SCOPE_URL).href,
      new URL("icons/icon-512.png", SCOPE_URL).href,
      new URL("fonts/inter-latin.woff2", SCOPE_URL).href,
      new URL("fonts/jetbrains-mono-latin.woff2", SCOPE_URL).href,
    ];
    await Promise.all(shellUrls.map(async (url) => {
      try {
        const response = await fetch(url, { cache: "no-cache" });
        await cacheResponse(cache, url, response);
      } catch (error) {
        if (url === SCOPE_URL.href) throw error;
      }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const cacheNames = await caches.keys();
    await Promise.all(cacheNames
      .filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME)
      .map((name) => caches.delete(name)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== SCOPE_URL.origin || url.pathname.startsWith("/api/") || url.pathname.startsWith(API_PREFIX)) return;

  if (request.mode === "navigate") {
    const scopePath = SCOPE_URL.pathname;
    const appPaths = new Set([scopePath, `${scopePath}index.html`, `${scopePath}flow_player.html`]);
    if (!appPaths.has(url.pathname)) return;
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        const cache = await caches.open(CACHE_NAME);
        await cacheResponse(cache, SCOPE_URL.href, response);
        await cacheResponse(cache, new URL("flow_player.html", SCOPE_URL).href, response);
        return response;
      } catch {
        const cache = await caches.open(CACHE_NAME);
        return await cache.match(request, { ignoreSearch: true })
          || await cache.match(SCOPE_URL.href)
          || Response.error();
      }
    })());
    return;
  }

  if (url.pathname === MANIFEST_PATH) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      try {
        const response = await fetch(request);
        await cacheResponse(cache, request, response);
        return response;
      } catch {
        return await cache.match(request) || Response.error();
      }
    })());
    return;
  }

  if (url.pathname.startsWith(ICON_PREFIX) || url.pathname.startsWith(FONT_PREFIX)) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match(request);
      if (cached) return cached;
      const response = await fetch(request);
      await cacheResponse(cache, request, response);
      return response;
    })());
    return;
  }

  if (url.pathname.startsWith(PACK_PREFIX)) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      try {
        const response = await fetch(request);
        await cacheResponse(cache, request, response);
        await trimPackCache(cache);
        return response;
      } catch {
        return await cache.match(request) || Response.error();
      }
    })());
  }
});
