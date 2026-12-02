"use strict";

window.StockMonitorWorkspace = (() => {
  const routes = Object.freeze({ observer: "/overview", investor: "/monitor", research: "/replay" });
  let profile = null;
  let googleAvailable = false;
  const settings = document.querySelector("#account-preferences");
  const credentials = document.querySelector("#account-credentials");
  const error = document.querySelector("#account-error");

  function storageKey(key) {
    return profile ? `${key}:account:${profile.id}` : key;
  }

  function rememberedSymbol() {
    try {
      return profile ? sessionStorage.getItem(storageKey("stock-monitor.selected-symbol")) : null;
    } catch {
      return null;
    }
  }

  function rememberSymbol(symbol) {
    if (!profile || !/^[A-Z0-9]{2,8}$/.test(symbol || "")) return;
    try {
      sessionStorage.setItem(storageKey("stock-monitor.selected-symbol"), symbol);
    } catch {
      // Storage may be unavailable in a private browser session.
    }
  }

  const callback = location.origin + "/api/account/google/callback";
  let client;
  function unwrap({ data, error }) {
    if (error) throw error;
    return data;
  }

  function profileFrom(user) {
    if (!user) return null;
    const mode = user.user_metadata?.stock_monitor_mode;
    return { id: user.id, username: user.email, mode: Object.hasOwn(routes, mode) ? mode : null };
  }

  async function request(path, method = "GET", body) {
    if (path === "session") {
      const result = await fetch("/api/auth/config", { signal: AbortSignal.timeout(12000) });
      if (!result.ok) throw new Error("Chưa kết nối được dịch vụ đăng nhập.");
      const config = await result.json();
      client = window.supabase.createClient(config.url, config.publishable_key, {
        auth: { flowType: "pkce", storageKey: "stock-monitor-auth-v1" },
      });
      googleAvailable = true;
      unwrap(await client.auth.initialize());
      return profileFrom(unwrap(await client.auth.getSession()).session?.user);
    }
    if (path === "logout") {
      unwrap(await client.auth.signOut({ scope: "local" }));
      return null;
    }
    if (path === "mode") {
      return profileFrom(unwrap(await client.auth.updateUser({ data: { stock_monitor_mode: body.mode } })).user);
    }
    const credentials = { email: body.email.trim(), password: body.password };
    if (path === "login") return profileFrom(unwrap(await client.auth.signInWithPassword(credentials)).user);
    const data = unwrap(await client.auth.signUp({ ...credentials, options: { emailRedirectTo: callback } }));
    return profileFrom(data.session?.user);
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function showSettings(focus = false) {
    credentials.hidden = true;
    settings.hidden = false;
    document.querySelector("#account-display-name").textContent = profile.username;
    const selected = Array.from(settings.querySelectorAll('input[name="mode"]'))
      .find(input => input.value === profile.mode);
    if (selected) selected.checked = true;
    if (focus) document.querySelector("#account-mode-heading").focus();
  }

  function returnToWorkspace() {
    window.location.replace(routes[profile.mode]);
  }

  async function signOut() {
    await request("logout", "POST");
    window.location.replace("/monitor");
  }

  function attachAccountMenu(link) {
    const menu = document.createElement("details");
    menu.className = "workspace-account-menu";
    const label = document.createElement("summary");
    label.textContent = "Tài khoản";
    const actions = document.createElement("div");
    actions.className = "workspace-account-actions";
    const identity = document.createElement("span");
    identity.textContent = profile.username;
    const logout = document.createElement("button");
    logout.type = "button";
    logout.className = "quiet";
    logout.textContent = "Đăng xuất";
    const status = document.createElement("span");
    status.setAttribute("role", "status");
    logout.addEventListener("click", async () => {
      logout.disabled = true;
      status.textContent = "";
      try {
        await signOut();
      } catch (failure) {
        status.textContent = failure.message;
        logout.disabled = false;
      }
    });
    link.replaceWith(menu);
    link.textContent = "Đổi chế độ";
    link.hidden = false;
    actions.append(identity, link, logout, status);
    menu.append(label, actions);
  }

  function attachAccountForms() {
    const auth = document.querySelector("#account-auth-form");
    const toggle = document.querySelector("#account-auth-toggle");
    const modeForm = document.querySelector("#account-mode-form");
    const logout = document.querySelector("#account-logout");
    const { email: username, password } = auth.elements;
    const heading = document.querySelector("#account-heading");
    const usernameRule = document.querySelector("#account-username-rule");
    const passwordRule = document.querySelector("#account-password-rule");
    let registering = false;

    toggle.addEventListener("click", () => {
      registering = !registering;
      const title = registering ? "Tạo tài khoản" : "Đăng nhập";
      heading.textContent = title;
      document.querySelector("#account-submit").textContent = title;
      usernameRule.hidden = passwordRule.hidden = !registering;
      for (const [input, rule] of [[username, usernameRule], [password, passwordRule]]) {
        if (registering) input.setAttribute("aria-describedby", rule.id);
        else input.removeAttribute("aria-describedby");
      }
      password.autocomplete = registering ? "new-password" : "current-password";
      password.minLength = registering ? 12 : 1;
      toggle.textContent = registering ? "Quay lại đăng nhập" : "Tạo tài khoản";
      showError("");
      heading.focus();
    });

    async function submit(button, action) {
      button.disabled = true;
      showError("");
      try {
        await action();
      } catch (failure) {
        showError(failure.message);
      } finally {
        button.disabled = false;
      }
    }

    auth.addEventListener("submit", event => {
      event.preventDefault();
      const form = new FormData(auth);
      submit(document.querySelector("#account-submit"), async () => {
        profile = await request(registering ? "register" : "login", "POST", Object.fromEntries(form));
        password.value = "";
        if (!profile) {
          document.querySelector("#account-notice").hidden = false;
          return;
        }
        if (profile.mode) returnToWorkspace();
        else showSettings(true);
      });
    });

    modeForm.addEventListener("submit", event => {
      event.preventDefault();
      submit(modeForm.querySelector('button[type="submit"]'), async () => {
        profile = await request("mode", "PUT", { mode: new FormData(modeForm).get("mode") });
        returnToWorkspace();
      });
    });

    logout.addEventListener("click", () => {
      submit(logout, signOut);
    });
  }

  async function load() {
    const progress = document.querySelector("#account-progress");
    try {
      profile = await request("session");
      if (settings) {
        attachAccountForms();
        const googleButton = document.querySelector("#account-google");
        googleButton.hidden = !googleAvailable;
        googleButton.addEventListener("click", async event => {
          event.preventDefault();
          try {
            unwrap(await client.auth.signInWithOAuth({ provider: "google", options: { redirectTo: callback } }));
          } catch (failure) {
            showError(failure.message);
          }
        });
        const googleStatus = new URLSearchParams(location.search).get("google");
        if (googleStatus) history.replaceState(null, "", location.pathname);
        if (profile?.mode && (googleStatus === "ok" || location.pathname === "/api/account/google/callback")) {
          returnToWorkspace();
          return;
        }
        if (profile) showSettings(googleStatus === "ok");
        else credentials.hidden = false;
        if (googleStatus === "error") showError("Chưa đăng nhập được với Google. Hãy thử lại.");
        if (googleStatus === "configuration") showError("Google chưa được cấu hình trên máy này.");
        return;
      }
      if (profile && !profile.mode) {
        window.location.replace("/account");
        return;
      }
      const mode = profile?.mode || (location.pathname === "/overview" ? "observer" : "");
      if (mode) document.body.dataset.workspaceMode = mode;
      document.querySelectorAll("[data-workspace-account]").forEach(link => {
        if (profile) attachAccountMenu(link);
        else link.hidden = false;
      });
      document.querySelectorAll("[data-workspace-replay-link]").forEach(link => { link.href = "/replay"; });
      document.querySelectorAll("[data-workspace-research-link]").forEach(link => {
        link.hidden = mode !== "research";
      });
    } catch (failure) {
      if (settings) {
        showError(failure.message);
        document.querySelector("#account-retry").hidden = false;
      }
    } finally {
      if (progress) progress.hidden = true;
    }
  }

  const ready = load();
  window.addEventListener("pageshow", event => {
    if (event.persisted && profile) window.location.reload();
  });
  async function saveReview(review) {
    if (!profile) throw new Error("Hãy đăng nhập để lưu nhãn rà soát.");
    unwrap(await client.from("stock_monitor_reviews").insert({ owner_id: profile.id, review }));
  }
  return Object.freeze({ ready, storageKey, rememberedSymbol, rememberSymbol, saveReview });
})();
