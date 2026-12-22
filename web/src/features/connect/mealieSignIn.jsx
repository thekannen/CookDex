import React from "react";

import { api } from "../../utils.jsx";

// Signs in to Mealie once. The server makes itself an API key and saves that;
// the password isn't kept. Resolves with { ok, detail, settings }.
export async function signInToMealie({ address, username, password }) {
  const result = await api("/settings/connect/mealie", {
    method: "POST",
    body: { mealie_url: address.trim(), username: username.trim(), password },
    timeout: 60000,
  });
  if (!result?.ok) throw new Error(result?.detail || "Couldn't sign in to Mealie.");
  return result;
}

// Username and password for Mealie. `idPrefix` keeps ids unique on a page.
export function SignInFields({ idPrefix, username, password, onUsername, onPassword }) {
  return (
    <>
      <div className="welcome-field">
        <label htmlFor={`${idPrefix}-username`}>Mealie username or email</label>
        <input
          id={`${idPrefix}-username`}
          type="text"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          value={username}
          onChange={(e) => onUsername(e.target.value)}
        />
      </div>
      <div className="welcome-field">
        <label htmlFor={`${idPrefix}-password`}>Mealie password</label>
        <input
          id={`${idPrefix}-password`}
          type="password"
          autoComplete="off"
          aria-describedby={`${idPrefix}-password-note`}
          value={password}
          onChange={(e) => onPassword(e.target.value)}
        />
        <p id={`${idPrefix}-password-note`} className="muted tiny">
          Used once to make an API key named CookDex in your Mealie account. CookDex keeps the key, not the password.
        </p>
      </div>
    </>
  );
}
