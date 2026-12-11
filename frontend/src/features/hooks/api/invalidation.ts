import type { QueryClient } from "@tanstack/react-query";

import { isProjectInventoryKeyForFamily } from "../../projects/model";
import { hooksManagementKeys } from "./keys";

export async function invalidateHooksQueries(queryClient: QueryClient): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: hooksManagementKeys.all }),
    // Project hook identities are resolved against the managed User specs.
    queryClient.invalidateQueries({ predicate: ({ queryKey }) => isProjectInventoryKeyForFamily(queryKey, "hooks") }),
  ]);
}
