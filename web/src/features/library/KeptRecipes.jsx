import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { formatDistanceToNow } from "date-fns";

import Sheet from "../../components/Sheet";
import { api } from "../../utils.jsx";
import { KEPT_QUERY } from "./keptQuery.mjs";
import { plural } from "../../plural.mjs";

const KIND_LABELS = {
  junk: "Isn't a recipe",
  review: "Might not be a recipe",
  rename: "Name could be cleaner",
  name_clash: "Cleaned-up name matches another recipe",
};

// Recipes someone chose to leave as they are. Cleanups skip them, and the
// Library doesn't flag them, until they change in Mealie or are checked again here.
export default function KeptRecipes({ count, onError }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const kept = useQuery({ ...KEPT_QUERY, enabled: open });
  const items = kept.data?.items || [];

  const forget = useMutation({
    mutationFn: (slugs) => api("/library/kept/forget", { method: "POST", body: { slugs } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["library-kept"] });
      queryClient.invalidateQueries({ queryKey: ["library"] });
    },
    onError: (exc) => onError?.(exc),
  });

  // Stay open while someone is working through the list, even once it's empty.
  if (!count && !open) return null;
  return (
    <>
      <button type="button" className="link-inline library-kept-link" onClick={() => setOpen(true)}>
        {plural(count, "recipe")} left as is
      </button>
      <Sheet
        open={open}
        onOpenChange={setOpen}
        className="review-sheet-small"
        title="Left as is"
        description="Cleanups skip these recipes and the Library doesn't flag them. One that changes in Mealie is checked again on its own. Check one again now to see it on the next scan."
        footer={
          <>
            <Sheet.Close className="ghost">Close</Sheet.Close>
            {items.length > 1 ? (
              <button
                type="button"
                className="ghost"
                disabled={forget.isPending}
                onClick={() => forget.mutate(items.map((item) => item.slug))}
              >
                Check all {items.length} again
              </button>
            ) : null}
          </>
        }
      >
        {kept.isLoading ? <p className="muted">Loading…</p> : null}
        {kept.isSuccess && items.length === 0 ? <p className="muted">Nothing is left as is now. Every recipe is checked on the next scan.</p> : null}
        <ul className="review-list">
          {items.map((item) => (
            <li key={item.slug} className="review-row">
              <span />
              <span className="review-row-main">
                <strong>{item.name || item.slug}</strong>
                <span className="muted tiny">
                  {KIND_LABELS[item.kind] || "Left as is"}
                  {item.at ? ` · ${formatDistanceToNow(new Date(item.at), { addSuffix: true })}` : ""}
                  {item.by ? ` by ${item.by}` : ""}
                </span>
              </span>
              <button
                type="button"
                className="ghost small review-leave"
                disabled={forget.isPending}
                onClick={() => forget.mutate([item.slug])}
              >
                Check again
              </button>
            </li>
          ))}
        </ul>
      </Sheet>
    </>
  );
}
