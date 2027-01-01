/**
 * Login view: single admin password form -> POST /api/login, with EN | ID toggle.
 */

import { api } from "../api.js";
import { clearEl, h } from "../dom.js";
import { getLang, langToggleControl, t } from "../i18n.js";
import { icon } from "../icons.js";

function resolveLoginBrand(siteInfo) {
  const name =
    siteInfo && typeof siteInfo.name === "string" && siteInfo.name.trim()
      ? siteInfo.name.trim()
      : t("app.brandTitle");
  const lang = getLang();
  const rawSub =
    siteInfo && typeof siteInfo === "object"
      ? (lang === "id" ? siteInfo.subtitle_id : siteInfo.subtitle_en)
      : "";
  const subtitle =
    typeof rawSub === "string" && rawSub.trim()
      ? rawSub.trim()
      : t("login.subtitle");
  return { name, subtitle };
}

export function renderLogin(container, { onSuccess, notice = "", siteInfo = null } = {}) {
  clearEl(container);
  const brand = resolveLoginBrand(siteInfo);

  const errorBanner = h("div", {
    className: "alert alert-danger",
    role: "alert",
    style: { display: notice ? "flex" : "none" },
  });
  const errorText = h("span", null, notice);
  errorBanner.appendChild(icon("alert", 16));
  errorBanner.appendChild(errorText);

  const passwordInput = h("input", {
    id: "login-password",
    type: "password",
    className: "input",
    placeholder: t("login.passwordPlaceholder"),
    autocomplete: "current-password",
    required: true,
  });

  const submitBtn = h(
    "button",
    { type: "submit", className: "btn btn-primary btn-block" },
    t("login.submit"),
  );

  function showError(msg) {
    errorText.textContent = msg;
    errorBanner.style.display = "flex";
  }

  function clearError() {
    errorText.textContent = "";
    errorBanner.style.display = "none";
  }

  const form = h(
    "form",
    { novalidate: true },
    errorBanner,
    h(
      "div",
      { className: "form-group" },
      h("label", { className: "form-label", htmlFor: "login-password", for: "login-password" }, t("login.passwordLabel")),
      passwordInput,
    ),
    submitBtn,
  );

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearError();
    const password = passwordInput.value;
    if (!password) {
      showError(t("login.emptyPassword"));
      passwordInput.focus();
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = t("login.verifying");

    try {
      await api.login(password);
      passwordInput.value = "";
      if (onSuccess) onSuccess();
    } catch (err) {
      if (err.status === 401) {
        showError(t("login.wrongPassword"));
      } else if (err.status === 429) {
        showError(t("login.rateLimited"));
      } else {
        showError(t("login.failed", { message: err.message || t("login.networkError") }));
      }
      passwordInput.focus();
      passwordInput.select();
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = t("login.submit");
    }
  });

  const card = h(
    "div",
    { className: "login-card" },
    h(
      "div",
      { className: "login-top-row" },
      h("div", { className: "login-tagline" }, icon("shield", 14), t("login.tagline")),
      langToggleControl(),
    ),
    h(
      "div",
      { className: "login-brand" },
      h("div", { className: "login-brand-icon" }, icon("shield", 22)),
      h(
        "div",
        null,
        h("h1", null, brand.name),
        h("p", null, brand.subtitle),
      ),
    ),
    form,
    h(
      "p",
      { className: "text-muted text-sm", style: { margin: "16px 0 0", textAlign: "center" } },
      t("login.footerNote"),
    ),
  );

  container.appendChild(h("main", { className: "login-page" }, card));
  passwordInput.focus();
}
