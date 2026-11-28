import { api } from "../../utils.jsx";

// Recipes left as is. Changed only by keeping or forgetting one, which
// invalidate this key, so it can be reused for a while.
export const KEPT_QUERY = {
  queryKey: ["library-kept"],
  queryFn: () => api("/library/kept"),
  staleTime: 30_000,
};
