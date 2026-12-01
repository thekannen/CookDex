import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import Icon from "../../components/Icon";
import { api } from "../../utils.jsx";

// Stops one or more running or queued jobs. Asks once first: a job stopped
// part-way keeps whatever it already changed in Mealie. Pass queued when none
// has started, so the question doesn't talk about changes already made.
export default function StopRunButton({ runIds, label = "Stop", what = "this job", queued = false, onStopped, onError }) {
  const queryClient = useQueryClient();
  const [asking, setAsking] = useState(false);
  const ids = (runIds || []).filter(Boolean);
  // The button and its question replace each other, so focus moves with
  // them: to "Stop it", and back to the button after "Keep going".
  const [keptGoing, setKeptGoing] = useState(false);

  const stop = useMutation({
    mutationFn: async () => {
      // A job can finish between the click and the request; that's not an error.
      const outcomes = await Promise.allSettled(ids.map((id) => api(`/runs/${id}/cancel`, { method: "POST" })));
      const failed = outcomes.find((o) => o.status === "rejected" && !/cannot be canceled/i.test(String(o.reason?.message || o.reason)));
      if (failed) throw failed.reason;
    },
    onSuccess: () => {
      setAsking(false);
      for (const id of ids) queryClient.invalidateQueries({ queryKey: ["run", id] });
      queryClient.invalidateQueries({ queryKey: ["runs"] });
      queryClient.invalidateQueries({ queryKey: ["library"] });
      queryClient.invalidateQueries({ queryKey: ["discover"] });
      onStopped?.();
    },
    onError: (exc) => {
      setAsking(false);
      onError?.(exc);
    },
  });

  if (!ids.length) return null;

  if (!asking) {
    return (
      <button type="button" className="ghost small" autoFocus={keptGoing} onClick={() => setAsking(true)} disabled={stop.isPending}>
        <Icon name="x-circle" /> {label}
      </button>
    );
  }
  return (
    <span className="stop-run-confirm" role="group" aria-label={`Stop ${what}?`}>
      <span className="muted tiny">Stop {what}? {queued ? "Nothing has changed yet." : "Changes it already made stay."}</span>
      <button type="button" className="danger small" autoFocus onClick={() => stop.mutate()} disabled={stop.isPending}>
        {stop.isPending ? "Stopping…" : "Stop it"}
      </button>
      <button type="button" className="ghost small" onClick={() => { setKeptGoing(true); setAsking(false); }} disabled={stop.isPending}>
        Keep going
      </button>
    </span>
  );
}
