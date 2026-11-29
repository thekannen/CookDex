import React from "react";

import Icon from "./Icon";

// What a page shows when it couldn't load: the reason and a way to try again,
// never an empty state that looks like there's nothing there.
// `title` replaces "Couldn't load {what}." and `retryLabel` the button text.
export default function LoadError({ what, title, error, onRetry, retrying, retryLabel = "Try again" }) {
  const reason = String(error?.message || error || "").trim();
  return (
    <div className="load-error" role="alert">
      <Icon name="x-circle" />
      <div>
        <strong>{title || `Couldn't load ${what}.`}</strong>
        {reason ? <p className="muted">{reason}</p> : null}
      </div>
      {onRetry ? (
        <button type="button" className="ghost small" onClick={onRetry} disabled={retrying}>
          {retrying ? "Trying…" : retryLabel}
        </button>
      ) : null}
    </div>
  );
}
