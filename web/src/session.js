// The signed-in session: the one owner of the tokens. They are held in this tab's sessionStorage (`storage`), sent
// only in `Authorization` to the CARVIS API and to the Supabase project, and never logged, put in a URL or shown.
// A refresh happens a minute before expiry, once however many requests need it. Sign-out clears the tab's storage
// first, then tells the issuer (best effort).

import {
  AuthFailure, clearAll, codeChallenge, codeRequest, loadSession, needsRefresh, newVerifier, refreshRequest,
  saveSession, sessionFrom, signOutRequest, verifyRequest,
} from "./auth.js";

export class SessionEnded extends Error {
  constructor() {
    super("session ended");
  }
}

export class Session {
  #config;
  #fetch;
  #storage;
  #now;
  #crypto;
  #refreshing = null;
  #generation = 0;

  constructor({ config, fetchFn, storage, now = () => Date.now(), crypto = globalThis.crypto }) {
    this.#config = config;
    this.#fetch = fetchFn;
    this.#storage = storage;
    this.#now = now;
    this.#crypto = crypto;
  }

  get signedIn() {
    return loadSession(this.#storage) !== null;
  }

  async #post({ url, init }) {
    let response;
    try {
      response = await this.#fetch(url, init);
    } catch {
      throw new AuthFailure("unavailable");
    }
    return { status: response.status, text: await response.text().catch(() => "") };
  }

  /** Sends the sign-in email. The PKCE verifier is created, used for the challenge, and dropped. */
  async sendCode(email) {
    const challenge = await codeChallenge(newVerifier(this.#crypto), this.#crypto);
    const { status } = await this.#post(codeRequest(this.#config, email, challenge));
    if (status < 200 || status > 299) sessionFrom(status, "", 0); // throws the failure for the status
  }

  async verify(email, code) {
    const { status, text } = await this.#post(verifyRequest(this.#config, email, code));
    const session = sessionFrom(status, text, this.#now());
    this.#generation += 1;
    saveSession(this.#storage, session);
  }

  /** A current access token, refreshed when about to expire. Throws `SessionEnded` when there is none any more. */
  async accessToken() {
    const held = loadSession(this.#storage);
    if (!held) throw new SessionEnded();
    if (!needsRefresh(held, this.#now())) return held.accessToken;
    if (!this.#refreshing) {
      const generation = this.#generation;
      this.#refreshing = this.#refresh(held, generation).finally(() => {
        this.#refreshing = null;
      });
    }
    return this.#refreshing;
  }

  async #refresh(held, generation) {
    // Unreachable issuer: AuthFailure("unavailable"), and the session stays for a later try.
    const result = await this.#post(refreshRequest(this.#config, held.refreshToken));
    // Signed out (or in again) meanwhile: never bring that session back.
    if (generation !== this.#generation) throw new SessionEnded();
    let session;
    try {
      session = sessionFrom(result.status, result.text, this.#now());
    } catch (failure) {
      if (failure.kind !== "rejected") throw failure;
      this.end(); // the refresh token is no longer valid: the session is over
      throw new SessionEnded();
    }
    saveSession(this.#storage, session);
    return session.accessToken;
  }

  /** Ends the session in this tab at once: storage cleared, any refresh in flight disowned. Returns the old token. */
  end() {
    const held = loadSession(this.#storage);
    this.#generation += 1;
    clearAll(this.#storage);
    return held?.accessToken ?? null;
  }

  /** Signs out: this tab forgets everything first, then the issuer is told (its answer does not matter). */
  async signOut() {
    const token = this.end();
    if (token) {
      try {
        const { url, init } = signOutRequest(this.#config, token);
        await this.#fetch(url, init);
      } catch {
        // best effort: the tab has already forgotten the session
      }
    }
  }
}
