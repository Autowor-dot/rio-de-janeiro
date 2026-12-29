/* ==========================================================================
   Rio de Janeiro — Server-side Administrator Authentication
   --------------------------------------------------------------------------
   Sign-in is verified by the ticketing server (PBKDF2 password hash checked
   against the shared database). On success the server sets an HttpOnly,
   SameSite=Lax session cookie. No password, session token or admin secret is
   ever stored in or readable by this JavaScript.

   window.RIO_AUTH API:
     login(email, password) -> Promise<{email, expiresAt}>   (throws on failure)
     logout()               -> Promise<void>
     me()                   -> Promise<{authenticated, email, expiresAt}>
     requireAuth(nextPage)  -> Promise<user|null>  (redirects to login if needed)
     redirectToLogin(nextPage)
     isDemo: false
   ========================================================================== */
(function () {
  'use strict';

  let cachedUser = null;

  function loginUrlFor(nextPage) {
    const target = nextPage || 'admin-dashboard.html';
    return `admin-login.html?next=${encodeURIComponent(target)}`;
  }

  async function api(path, options) {
    const opts = options || {};
    let res;
    try {
      res = await fetch(path, {
        method: opts.method || 'GET',
        headers: Object.assign({ Accept: 'application/json' }, opts.json ? { 'Content-Type': 'application/json' } : {}),
        body: opts.json ? JSON.stringify(opts.json) : undefined,
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (_) {
      const err = new Error('Could not reach the server. Check your internet connection and try again.');
      err.status = 0;
      throw err;
    }
    let data = null;
    const text = await res.text();
    if (text) { try { data = JSON.parse(text); } catch (_) { data = null; } }
    if (!res.ok) {
      const err = new Error((data && data.error) || 'Sign-in failed. Please try again.');
      err.status = res.status;
      err.code = data && data.code;
      throw err;
    }
    return data;
  }

  async function login(email, password) {
    const data = await api('/api/admin/login', { method: 'POST', json: { email, password } });
    cachedUser = { authenticated: true, email: data.email, expiresAt: data.expiresAt };
    return cachedUser;
  }

  async function logout() {
    cachedUser = null;
    try {
      await fetch('/api/admin/logout', {
        method: 'POST',
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (_) { /* cookie will expire server-side / by browser */ }
  }

  async function me() {
    try {
      const data = await api('/api/admin/me');
      if (data && data.authenticated) {
        cachedUser = { authenticated: true, email: data.email, expiresAt: data.expiresAt };
      } else {
        cachedUser = null;
      }
      return cachedUser || { authenticated: false };
    } catch (err) {
      if (err.status === 0) return { authenticated: false, offline: true };
      cachedUser = null;
      return { authenticated: false };
    }
  }

  function redirectToLogin(nextPage) {
    const target = nextPage || (location.pathname.split('/').pop() || 'admin-dashboard.html') + location.search;
    window.location.replace(loginUrlFor(target));
  }

  async function requireAuth(nextPage) {
    const user = await me();
    if (user && user.authenticated) return user;
    redirectToLogin(nextPage);
    return null;
  }

  function isAuthenticated() {
    return Boolean(cachedUser && cachedUser.authenticated);
  }

  window.RIO_AUTH = {
    login,
    logout,
    me,
    requireAuth,
    redirectToLogin,
    isAuthenticated,
    isDemo: false,
  };
})();
