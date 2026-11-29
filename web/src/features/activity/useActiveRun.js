import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { api } from "../../utils.jsx";

// On opening a page, find a run of its own that's still going (an apply
// started before you left), so the page can show it and stay locked. Reads
// the run list the app already polls; it fetches only if nothing has yet.
export function useActiveRunOnMount(match, onFound) {
  const queryClient = useQueryClient();
  useEffect(() => {
    let active = true;
    queryClient
      .ensureQueryData({ queryKey: ["runs", "all"], queryFn: () => api("/runs") })
      .then((payload) => {
        const run = (payload?.items || []).find((r) => (r.status === "queued" || r.status === "running") && match(r));
        if (active && run) onFound(run);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);
}
