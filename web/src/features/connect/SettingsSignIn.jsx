import React, { useState } from "react";
import { useMutation } from "@tanstack/react-query";

import Icon from "../../components/Icon";
import { normalizeErrorMessage } from "../../utils.jsx";
import { SignInFields, signInToMealie } from "./mealieSignIn.jsx";

// Settings' other way to connect Mealie: sign in instead of pasting a key.
// Uses the address typed above, saved or not.
export default function SettingsSignIn({ address, onConnected }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState(null); // { ok, text }

  const connect = useMutation({
    mutationFn: () => signInToMealie({ address, username, password }),
    onSuccess: (result) => {
      setPassword("");
      setMessage({ ok: true, text: `${result.detail} The new API key is saved.` });
      onConnected(result);
    },
    onError: (exc) => setMessage({ ok: false, text: normalizeErrorMessage(exc?.message || exc) }),
  });

  function submit(event) {
    event.preventDefault();
    if (!address.trim() || !username.trim() || !password) {
      setMessage({ ok: false, text: "Enter the Mealie address above, and your Mealie username and password." });
      return;
    }
    connect.mutate();
  }

  return (
    <details className="mealie-sign-in">
      <summary>Sign in to Mealie instead of pasting a token</summary>
      <form onSubmit={submit} noValidate>
        <SignInFields idPrefix="settings-mealie" username={username} password={password} onUsername={setUsername} onPassword={setPassword} />
        <button type="submit" className="ghost" disabled={connect.isPending}>
          <Icon name={connect.isPending ? "refresh" : "zap"} /> {connect.isPending ? "Signing in…" : "Sign in and save"}
        </button>
        {message ? <p className={`tiny ${message.ok ? "success-text" : "danger-text"}`} role={message.ok ? "status" : "alert"}>{message.text}</p> : null}
      </form>
    </details>
  );
}
