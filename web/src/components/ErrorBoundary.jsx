import React from "react";

import Icon from "./Icon";

// After an upgrade, a page not opened yet can fail to load (its file is gone
// from the server), and any page can hit a render error. Either way, say so
// with a way out instead of a blank app. `resetKey` (the page) clears it, so
// moving to another page works without a reload.
export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null, resetKey: props.resetKey };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  static getDerivedStateFromProps(props, state) {
    if (props.resetKey !== state.resetKey) return { error: null, resetKey: props.resetKey };
    return null;
  }

  componentDidCatch(error, info) {
    console.error("Page failed to show", error, info?.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const message = String(error?.message || error || "");
    const chunk = /dynamically imported module|Importing a module script failed|Loading chunk|Failed to fetch/i.test(message);
    return (
      <div className="load-error" role="alert">
        <Icon name="x-circle" />
        <div>
          <strong>{chunk ? "This page couldn't load." : "Something went wrong showing this page."}</strong>
          <p className="muted">
            {chunk ? "CookDex was probably updated since this tab opened. Reloading picks up the new version." : message}
          </p>
        </div>
        <button type="button" className="primary small" onClick={() => window.location.reload()}>
          <Icon name="refresh" /> Reload
        </button>
      </div>
    );
  }
}
