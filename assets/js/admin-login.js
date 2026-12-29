/* ==========================================================================
   Rio de Janeiro — Administrator Login UI
   Credentials are verified server-side by RIO_AUTH (HttpOnly session cookie).
   ========================================================================== */
(function () {
  'use strict';

  const auth = window.RIO_AUTH;
  const form = document.getElementById('login-form');
  const emailInput = document.getElementById('login-email');
  const passwordInput = document.getElementById('login-password');
  const errorBox = document.getElementById('login-error');
  const emailError = document.getElementById('login-email-error');
  const passwordError = document.getElementById('login-password-error');
  const submitBtn = form ? form.querySelector('button[type="submit"]') : null;

  function safeNext() {
    const params = new URLSearchParams(window.location.search);
    const next = params.get('next') || 'admin-dashboard.html';
    // Only same-origin local pages (and a ticket check-in link) are allowed, to avoid open redirects.
    if (/^[a-z0-9._-]+\.html$/i.test(next)) return next;
    if (/^verify\.html\?t=[A-Za-z0-9_-]{1,64}$/.test(next)) return next;
    return 'admin-dashboard.html';
  }

  function clearErrors() {
    errorBox.classList.remove('is-visible');
    errorBox.textContent = '';
    [emailInput, passwordInput].forEach((i) => i.classList.remove('is-invalid'));
    [emailError, passwordError].forEach((e) => { e.textContent = ''; e.classList.remove('is-visible'); });
  }

  function fieldError(input, hint, message) {
    input.classList.add('is-invalid');
    hint.textContent = message;
    hint.classList.add('is-visible');
  }

  if (auth && typeof auth.me === 'function') {
    auth.me().then((user) => {
      if (user && user.authenticated) window.location.replace(safeNext());
    });
  }

  form?.addEventListener('submit', async (e) => {
    e.preventDefault();
    clearErrors();

    const email = emailInput.value.trim();
    const password = passwordInput.value;
    let valid = true;

    if (!email) {
      fieldError(emailInput, emailError, 'Please enter your administrator email.');
      valid = false;
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      fieldError(emailInput, emailError, 'Please enter a valid email address.');
      valid = false;
    }
    if (!password) {
      fieldError(passwordInput, passwordError, 'Please enter your password.');
      valid = false;
    }
    if (!valid) {
      errorBox.textContent = 'Please correct the highlighted fields and try again.';
      errorBox.classList.add('is-visible');
      return;
    }

    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = 'Signing In…'; }
    try {
      await auth.login(email, password);
      window.location.replace(safeNext());
    } catch (err) {
      if (err.status === 401) {
        errorBox.textContent = 'Incorrect email or password. Please check your details and try again.';
      } else if (err.status === 429) {
        errorBox.textContent = err.message || 'Too many failed sign-in attempts. Please wait a few minutes and try again.';
      } else if (err.status === 0) {
        errorBox.textContent = 'Could not reach the server. Check your internet connection and try again.';
      } else {
        errorBox.textContent = err.message || 'Sign-in failed. Please try again.';
      }
      errorBox.classList.add('is-visible');
      passwordInput.classList.add('is-invalid');
      passwordInput.focus();
      if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = 'Sign In to Dashboard'; }
    }
  });

  [emailInput, passwordInput].forEach((input) => {
    input.addEventListener('input', clearErrors);
  });
})();
