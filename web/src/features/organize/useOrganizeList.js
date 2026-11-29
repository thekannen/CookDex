import { useQuery } from "@tanstack/react-query";

import { api } from "../../utils.jsx";

// One ["organize", kind] query for every Organize panel, so the same list is
// fetched and kept fresh the same way wherever it's read. Foods and units
// count recipes as they load, which takes longer on a big library.
export function useOrganizeList(kind, { enabled = true } = {}) {
  return useQuery({
    queryKey: ["organize", kind],
    queryFn: () => api(`/organize/${kind}`, { timeout: kind === "foods" || kind === "units" ? 120000 : 60000 }),
    enabled: Boolean(kind) && enabled,
    staleTime: 30000,
  });
}
