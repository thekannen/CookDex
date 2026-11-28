import React from "react";
import { useQuery } from "@tanstack/react-query";

import Icon from "./Icon";
import { api } from "../utils.jsx";

export const TERMS_QUERY_KEY = ["responsible-use"];

// Until an owner accepts Discover's responsible-use terms, every page but
// Discover itself says so and links there. It comes back whenever the terms
// change or the saved acceptance no longer checks out.
export default function TermsNotice({ signedIn, isOwner, onPage, onOpen }) {
  const status = useQuery({
    queryKey: TERMS_QUERY_KEY,
    queryFn: () => api("/discover/responsible-use"),
    enabled: signedIn,
    staleTime: 60_000,
  });
  if (!signedIn || onPage || !status.data || status.data.accepted) return null;
  return (
    <div className="terms-notice" role="status">
      <Icon name="shield" />
      <span>
        <strong>Discover has terms to accept.</strong>{" "}
        {isOwner
          ? "Read and accept them before Discover can look for new recipes."
          : "An owner has to accept them before Discover can look for new recipes."}
      </span>
      <button type="button" className={isOwner ? "primary small" : "ghost small"} onClick={onOpen}>
        {isOwner ? "Review the terms" : "Open Discover"}
      </button>
    </div>
  );
}
