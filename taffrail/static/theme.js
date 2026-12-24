// Light/dark theme for every page: "auto" follows the system setting, or the
// viewer picks light or dark on the map (kept per browser). Loaded in <head>,
// before the page renders, so it never flashes the wrong theme. Sets
// data-theme="light"|"dark" on <html>; pages style with :root[data-theme=dark]
// and listen for the "themechange" event. Plain script, no build step.
"use strict";

const THEME_KEY = "taffrail.theme";  // "light" | "dark"; absent means auto
const THEME_MEDIA = window.matchMedia("(prefers-color-scheme: dark)");

// Storage can be missing or throw (private windows, blocked site data):
// fall back to auto.
function themeSetting() {
  try {
    const v = localStorage.getItem(THEME_KEY);
    if (v === "light" || v === "dark") return v;
  } catch (e) { /* ignore */ }
  return "auto";
}

function effectiveTheme() {
  const setting = themeSetting();
  if (setting !== "auto") return setting;
  return THEME_MEDIA.matches ? "dark" : "light";
}

function applyTheme() {
  const theme = effectiveTheme();
  if (document.documentElement.dataset.theme === theme) return;
  document.documentElement.dataset.theme = theme;
  document.dispatchEvent(new CustomEvent("themechange", { detail: theme }));
}

function setThemeSetting(setting) {
  try {
    if (setting === "light" || setting === "dark") localStorage.setItem(THEME_KEY, setting);
    else localStorage.removeItem(THEME_KEY);
  } catch (e) { /* ignore */ }
  applyTheme();
}

applyTheme();
THEME_MEDIA.addEventListener("change", applyTheme);
// Another tab changed the setting.
window.addEventListener("storage", (e) => { if (e.key === THEME_KEY) applyTheme(); });
