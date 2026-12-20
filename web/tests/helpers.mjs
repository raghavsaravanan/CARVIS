// Test doubles: an in-memory Storage and a scripted fetch that records every request.

export class MemoryStorage {
  #items = new Map();
  getItem(key) { return this.#items.has(key) ? this.#items.get(key) : null; }
  setItem(key, value) { this.#items.set(key, String(value)); }
  removeItem(key) { this.#items.delete(key); }
  clear() { this.#items.clear(); }
  get length() { return this.#items.size; }
  keys() { return [...this.#items.keys()]; }
}

/** `replies` is a list of [status, body] or functions; an Error entry makes fetch reject. */
export function scriptedFetch(replies) {
  const seen = [];
  const fetchFn = async (url, init) => {
    seen.push({ url, init });
    const next = replies.shift();
    if (next === undefined) throw new Error("no scripted reply");
    if (next instanceof Error) throw next;
    const [status, body] = typeof next === "function" ? next(url, init) : next;
    return { status, text: async () => (typeof body === "string" ? body : JSON.stringify(body)) };
  };
  fetchFn.seen = seen;
  return fetchFn;
}

export const CONFIG = Object.freeze({
  apiBaseURL: "https://api.carvis.test",
  supabaseURL: "https://project.supabase.test",
  supabasePublishableKey: "sb_publishable_test",
});

export const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
export const OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7";
