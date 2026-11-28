import React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import Icon from "../../components/Icon";
import { TERMS_QUERY_KEY } from "../../components/TermsNotice.jsx";
import { DISCOVER_RESPONSIBLE_USE_URL } from "../../constants";
import { api } from "../../utils.jsx";

// Shown until an owner accepts, in place of Discover's run controls. Nothing
// runs the dredger before then: not a preview, an import or an automation.
// The terms text comes from the server, which records the hash of exactly
// what was shown when an owner accepts.
export default function ResponsibleUse({ terms, termsHash, canAccept, onError }) {
  const queryClient = useQueryClient();
  const accept = useMutation({
    mutationFn: () => api("/discover/responsible-use", { method: "POST", body: { terms_sha256: termsHash || "" } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["discover"] });
      queryClient.invalidateQueries({ queryKey: ["tasks"] });
      queryClient.invalidateQueries({ queryKey: TERMS_QUERY_KEY });
    },
    onError: (exc) => onError?.(exc),
  });

  return (
    <section className="discover-terms" aria-labelledby="discover-terms-title">
      <h3 id="discover-terms-title"><Icon name="shield" /> {terms?.title}</h3>
      <p>{terms?.intro}</p>
      <ul>
        {(terms?.points || []).map((point) => <li key={point}>{point}</li>)}
      </ul>
      <p className="muted tiny">
        {terms?.note}{" "}
        <a href={DISCOVER_RESPONSIBLE_USE_URL} target="_blank" rel="noreferrer">Read more about using Discover responsibly</a>
      </p>
      {canAccept ? (
        <button type="button" className="primary" disabled={accept.isPending} onClick={() => accept.mutate()}>
          {accept.isPending ? "Saving…" : "I understand and accept"}
        </button>
      ) : (
        <p className="muted">An owner has to accept this before anyone can use Discover.</p>
      )}
    </section>
  );
}
