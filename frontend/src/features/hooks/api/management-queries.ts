import { optimisticTags } from "../../../components/tags/optimistic-tags";
import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { queryPolicy, settleInvalidate } from "../../../lib/query";
import {
  createHook,
  disableHook,
  enableHook,
  fetchHooksInventory,
  fetchHookDetail,
  promoteHook,
  reconcileHook,
  setHookHarnesses,
  setHookTags,
  uninstallHook,
  unmanageHook,
} from "./management-client";
import { invalidateHooksQueries } from "./invalidation";
import { HOOKS_GC_TIME_MS, HOOKS_INVENTORY_REFETCH_INTERVAL_MS, HOOKS_STALE_TIME_MS, hooksManagementKeys } from "./keys";

export { invalidateHooksQueries } from "./invalidation";
export { hooksManagementKeys } from "./keys";

export function useHooksInventoryQuery(enabled = true) {
  return useQuery({
    queryKey: hooksManagementKeys.inventory(),
    enabled,
    queryFn: fetchHooksInventory,
    refetchInterval: HOOKS_INVENTORY_REFETCH_INTERVAL_MS,
    ...queryPolicy(HOOKS_STALE_TIME_MS, HOOKS_GC_TIME_MS),
  });
}

export function useSetHookTagsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: [...hooksManagementKeys.all, "tags"],
    mutationFn: ({ id, tags }: { id: string; tags: string[] }) =>
      setHookTags(id, tags),
    onMutate: ({ id, tags }) => optimisticTags(queryClient, { prefix: hooksManagementKeys.all, collectionKey: "inventory", collections: ["entries"], identity: "id", detail: hooksManagementKeys.detail(id) }, id, tags),
    onError: (_error, _variables, rollback) => rollback?.(),
    onSettled: () => queryClient.isMutating({ mutationKey: [...hooksManagementKeys.all, "tags"] }) === 1 ? invalidateHooksQueries(queryClient) : undefined,
  });
}

export function useEnableHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: enableHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useDisableHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: disableHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useSetHookHarnessesMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: setHookHarnesses,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useUninstallHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: uninstallHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useHookDetailQuery(id: string | null) {
  return useQuery({
    queryKey: hooksManagementKeys.detail(id ?? "__none__"),
    queryFn: () => fetchHookDetail(id!),
    enabled: Boolean(id),
    ...queryPolicy(HOOKS_STALE_TIME_MS, HOOKS_GC_TIME_MS),
  });
}

export function useCreateHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: createHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function usePromoteHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: promoteHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useReconcileHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: reconcileHook,
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

export function useUnmanageHookMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => unmanageHook(id),
    onSettled: settleInvalidate(queryClient, invalidateHooksQueries),
  });
}

