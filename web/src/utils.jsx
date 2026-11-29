import React from "react";
import {
  differenceInHours,
  differenceInMilliseconds,
  differenceInMinutes,
  isSameDay,
  isValid,
  parseISO,
} from "date-fns";

import { API } from "./constants";

function safeJsonParse(value) {
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

export function normalizeErrorMessage(raw) {
  const text = String(raw || "").trim();
  if (!text) {
    return "Request failed.";
  }
  const parsed = safeJsonParse(text);
  if (parsed && typeof parsed === "object") {
    const detail = parsed.detail ?? parsed.message ?? parsed.error;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
  }
  return text;
}

export function buildDefaultOptionValues(taskDefinition) {
  const values = {};
  for (const option of taskDefinition?.options || []) {
    if (option.multi) {
      values[option.key] = [];
    } else if (option.default !== undefined && option.default !== null) {
      values[option.key] = option.default;
    }
  }
  return values;
}

export function parseIso(value) {
  const raw = String(value || "").trim();
  if (!raw) {
    return null;
  }
  const parsed = parseISO(raw);
  if (isValid(parsed)) return parsed;
  const fallback = new Date(raw);
  return isValid(fallback) ? fallback : null;
}

export function formatDateTime(value) {
  const date = parseIso(value);
  if (!date) {
    return "-";
  }
  return date.toLocaleString();
}

export function formatDateTimeShort(value) {
  const date = parseIso(value);
  if (!date) return "-";
  const now = new Date();
  const timePart = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (isSameDay(date, now)) return timePart;
  return date.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + timePart;
}

function formatDurationMs(ms) {
  const safe = Math.max(0, Math.floor(ms));
  const totalSeconds = Math.floor(safe / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(
    2,
    "0"
  )}`;
}

export function formatRunTime(run) {
  const started = parseIso(run.started_at);
  if (!started) {
    return "--:--:--";
  }
  const finished = parseIso(run.finished_at);
  if (!finished) {
    if (String(run.status || "").toLowerCase() === "running") {
      return formatDurationMs(differenceInMilliseconds(Date.now(), started));
    }
    return "--:--:--";
  }
  return formatDurationMs(differenceInMilliseconds(finished, started));
}

export function formatRelativeTime(isoString) {
  const date = parseIso(isoString);
  if (!date) return "";
  const now = Date.now();
  const diff = differenceInMilliseconds(now, date);
  if (diff < 0) return "just now";
  if (diff < 60000) return "just now";
  if (diff < 3600000) return `${differenceInMinutes(now, date)}m ago`;
  if (diff < 86400000) return `${differenceInHours(now, date)}h ago`;
  if (diff < 604800000) return `${Math.floor(diff / 86400000)}d ago`;
  return `${Math.floor(diff / 604800000)}w ago`;
}

export function formatCountdown(isoString) {
  const date = parseIso(isoString);
  if (!date) return null;
  const diff = differenceInMilliseconds(date, Date.now());
  if (diff < 0) return "overdue";
  if (diff < 60000) return "< 1m";
  if (diff < 3600000) return `in ${Math.round(diff / 60000)}m`;
  if (diff < 86400000) {
    const h = Math.floor(diff / 3600000);
    const m = Math.round((diff % 3600000) / 60000);
    return `in ${h}h ${m}m`;
  }
  return `in ${Math.round(diff / 86400000)}d`;
}

export function runTypeLabel(run) {
  return run.schedule_id ? "Scheduled" : "Manual";
}

export function isOwnerRole(role) {
  return String(role || "").trim().toLowerCase() === "owner";
}

export function userRoleLabel(role) {
  return isOwnerRole(role) ? "Owner" : "Editor";
}

export function statusClass(status) {
  const value = String(status || "").toLowerCase();
  if (value === "succeeded") {
    return "success";
  }
  if (value === "running") {
    return "running";
  }
  if (value === "failed" || value === "canceled") {
    return "danger";
  }
  return "neutral";
}

function errorMessageFromPayload(payload, status) {
  if (payload && typeof payload === "object") {
    const detail = payload.detail ?? payload.message ?? payload.error;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (Array.isArray(detail) && detail.length > 0) {
      return detail.map((e) => e.msg || JSON.stringify(e)).join("; ");
    }
    return `Request failed (${status})`;
  }
  return `Request failed (${status})`;
}

// Called when a request outside /auth/ comes back 401: the session ended
// (expired, or signed out elsewhere). The app shows sign-in again.
let _onUnauthorized = null;
export function setUnauthorizedHandler(handler) {
  _onUnauthorized = handler;
}

// Copy text, also on plain-HTTP installs where navigator.clipboard is missing.
// Resolves true when it worked.
export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to the older way.
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  area.remove();
  return ok;
}

// Browser storage can be blocked (private modes, strict settings); what it
// remembers is a convenience, so a failure reads as nothing stored.
export function readStored(key) {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
export function writeStored(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // The choice still applies for this visit.
  }
}

// "smooth", unless the person asked for reduced motion.
export function scrollBehavior() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
}

// ETag cache: stores { etag, data } per GET path for 304 handling.
const _etagCache = new Map();

export async function api(path, options = {}) {
  const headers = { "X-Requested-With": "XMLHttpRequest", ...(options.headers || {}) };
  let body = options.body;
  const method = (options.method || "GET").toUpperCase();

  if (body && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }

  // Send If-None-Match for GET requests that have a cached ETag.
  if (method === "GET" && _etagCache.has(path)) {
    headers["If-None-Match"] = _etagCache.get(path).etag;
  }

  const externalSignal = options.signal;
  const timeoutMs = options.timeout ?? 30000;
  const controller = new AbortController();
  const timeoutId = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;

  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", () => controller.abort(), { once: true });
    }
  }

  try {
    const response = await fetch(`${API}${path}`, {
      ...options,
      headers,
      body,
      credentials: "include",
      signal: controller.signal,
    });

    // 304 Not Modified — return cached data without parsing.
    if (response.status === 304 && _etagCache.has(path)) {
      return _etagCache.get(path).data;
    }

    const contentType = response.headers.get("content-type") || "";
    let jsonPayload = null;
    let textPayload = "";

    if (contentType.includes("application/json")) {
      try {
        jsonPayload = await response.json();
      } catch {
        jsonPayload = null;
      }
    } else {
      textPayload = await response.text();
    }

    if (!response.ok) {
      if (response.status === 401 && !path.startsWith("/auth/")) _onUnauthorized?.();
      if (jsonPayload !== null) {
        throw new Error(errorMessageFromPayload(jsonPayload, response.status));
      }
      throw new Error(textPayload || `Request failed (${response.status})`);
    }

    // Cache ETag for future conditional requests.
    const etag = response.headers.get("etag");
    if (method === "GET" && etag) {
      const data = jsonPayload !== null ? jsonPayload : textPayload;
      _etagCache.set(path, { etag, data });
    }

    if (jsonPayload !== null) {
      return jsonPayload;
    }
    return textPayload;
  } finally {
    if (timeoutId !== null) clearTimeout(timeoutId);
  }
}

export function fieldFromOption(option, value, onChange, allValues = {}) {
  if (option.hidden) return null;
  if (option.hidden_when) {
    const conditions = Array.isArray(option.hidden_when) ? option.hidden_when : [option.hidden_when];
    if (conditions.some(({ key, value: trigger }) => allValues[key] === trigger)) return null;
  }

  const labelClass = option.dangerous ? "danger-text" : "";
  const hint = option.help_text ? (
    <p className="muted tiny" style={{ margin: 0 }}>{option.help_text}</p>
  ) : null;

  if (Array.isArray(option.choices) && option.choices.length > 0) {
    if (option.multi) {
      const selected = Array.isArray(value) ? value : [];
      const remove = (v) => onChange(option.key, selected.filter((x) => x !== v));
      const add = (v) => { if (v) onChange(option.key, [...selected, v]); };
      const remaining = option.choices.filter((c) => !selected.includes(c.value));
      return (
        // The group and the picker carry the label's text, so a screen reader
        // names both (the same option can show twice, so no shared id).
        <div key={option.key} className="chip-select tag-selector" role="group" aria-label={option.label}>
          <span className={labelClass} style={{ fontSize: "0.82rem", fontWeight: 600 }}>{option.label}</span>
          <div className="tag-selector-body">
            {selected.map((v) => {
              const choice = option.choices.find((c) => c.value === v);
              return (
                <span key={v} className="tag-item">
                  {choice?.label ?? v}
                  <button type="button" onClick={() => remove(v)} title={`Remove ${choice?.label ?? v}`} aria-label={`Remove ${choice?.label ?? v}`}>×</button>
                </span>
              );
            })}
            {remaining.length > 0 && (
              <select className="tag-add" aria-label={`Add to ${option.label}`} value="" onChange={(e) => add(e.target.value)}>
                <option value="">{selected.length === 0 ? "Pick to narrow it down…" : "Add another…"}</option>
                {remaining.map((c) => (
                  <option key={c.value} value={c.value}>{c.label}</option>
                ))}
              </select>
            )}
          </div>
          {selected.length === 0 && (
            <p className="muted tiny" style={{ margin: 0 }}>None picked, so all of them are included.</p>
          )}
          {selected.length > 0 && hint}
        </div>
      );
    }
    return (
      <label key={option.key} className="field">
        <span className={labelClass}>{option.label}</span>
        <select
          value={value ?? ""}
          onChange={(event) => onChange(option.key, event.target.value)}
        >
          {option.choices.map((c) => (
            <option key={c.value} value={c.value}>{c.label}</option>
          ))}
        </select>
        {hint}
      </label>
    );
  }

  if (option.type === "boolean") {
    return (
      <div key={option.key} style={{ display: "grid", gap: "0.2rem" }}>
        <label className="field field-inline">
          <span className={labelClass}>{option.label}</span>
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(event) => onChange(option.key, event.target.checked)}
          />
        </label>
        {hint}
      </div>
    );
  }

  if (option.type === "number") {
    return (
      <label key={option.key} className="field">
        <span className={labelClass}>{option.label}</span>
        <input
          type="number"
          value={value ?? ""}
          onChange={(event) => onChange(option.key, event.target.value)}
        />
        {hint}
      </label>
    );
  }

  if (option.type === "integer") {
    return (
      <label key={option.key} className="field">
        <span className={labelClass}>{option.label}</span>
        <input
          type="number"
          step="1"
          value={value ?? ""}
          onChange={(event) => onChange(option.key, event.target.value)}
        />
        {hint}
      </label>
    );
  }

  return (
    <label key={option.key} className="field">
      <span className={labelClass}>{option.label}</span>
      <input
        type="text"
        value={value ?? ""}
        onChange={(event) => onChange(option.key, event.target.value)}
      />
      {hint}
    </label>
  );
}

export function normalizeTaskOptions(task, values) {
  const payload = {};
  for (const option of task?.options || []) {
    const raw = values[option.key];
    if (raw === undefined || raw === null || raw === "") {
      continue;
    }
    if (option.multi) {
      if (Array.isArray(raw) && raw.length > 0) {
        payload[option.key] = raw;
      }
      continue;
    }
    if (option.type === "boolean") {
      payload[option.key] = Boolean(raw);
      continue;
    }
    if (option.type === "integer") {
      payload[option.key] = Number.parseInt(String(raw), 10);
      continue;
    }
    if (option.type === "number") {
      payload[option.key] = Number.parseFloat(String(raw));
      continue;
    }
    payload[option.key] = String(raw);
  }
  return payload;
}
