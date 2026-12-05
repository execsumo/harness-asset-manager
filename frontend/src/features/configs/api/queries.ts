import { fetchUserStoreRead, userReadKey, userReadPath, userStoreWriteOptions } from "../../../api/snapshot";
import { useUserSnapshot } from "../../projects/workspace";
import { optimisticTags } from "../../../components/tags/optimistic-tags";
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { settleInvalidate } from "../../../lib/query";
import { fetchJson, postJson, putJson } from "../../../api/http";
import type { ConfigsPayload, ConfigDiff } from "./types";

export const CONFIGS_KEYS = {
  all: ["configs"] as const,
  list: () => [...CONFIGS_KEYS.all, "list"] as const,
};

export const CONFIGS_REFETCH_INTERVAL_MS = 5_000;

export function useConfigsListQuery() {
  const snapshot = useUserSnapshot();
  return useQuery({
    queryKey: userReadKey(CONFIGS_KEYS.list(), snapshot),
    queryFn: ({ signal }) => fetchJson<ConfigsPayload>(userReadPath("/configs/", snapshot), { signal }),
    refetchInterval: CONFIGS_REFETCH_INTERVAL_MS,
  });
}

export async function invalidateConfigsQueries(queryClient: QueryClient): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: CONFIGS_KEYS.all });
}

export function useConfigDiffMutation() {
  const snapshot = useUserSnapshot();
  return useMutation({
    mutationFn: (harness: string) =>
      fetchUserStoreRead<ConfigDiff>(`/configs/${encodeURIComponent(harness)}/diff`, { snapshot }),
  });
}

export function useEnableConfigMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (harness: string) => postJson(`/configs/${encodeURIComponent(harness)}/enable`),
    onSettled: settleInvalidate(queryClient, invalidateConfigsQueries),
  });
}

export function useDisableConfigMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (harness: string) => postJson(`/configs/${encodeURIComponent(harness)}/disable`),
    onSettled: settleInvalidate(queryClient, invalidateConfigsQueries),
  });
}

export function useRestoreConfigMutation() {
  const snapshot = useUserSnapshot();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ harness, userStoreRevision }: { harness: string; userStoreRevision?: string | null }) =>
      postJson(
        `/configs/${encodeURIComponent(harness)}/restore`,
        undefined,
        userStoreWriteOptions(snapshot ? userStoreRevision ?? null : undefined),
      ),
    onSettled: settleInvalidate(queryClient, invalidateConfigsQueries),
  });
}

export function useCaptureConfigsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (explicit: boolean) => postJson(`/configs/capture?explicit=${explicit}`),
    onSettled: settleInvalidate(queryClient, invalidateConfigsQueries),
  });
}

export function useSetConfigTagsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: [...CONFIGS_KEYS.all, "tags"],
    mutationFn: async ({ harness, tags }: { harness: string; tags: string[] }) => {
      await putJson(`/configs/${encodeURIComponent(harness)}/tags`, { tags });
    },
    onMutate: ({ harness, tags }) => optimisticTags(queryClient, { prefix: CONFIGS_KEYS.all, identity: "harness", collectionKey: "list", config: true }, harness, tags),
    onError: (_error, _variables, rollback) => rollback?.(),
    onSettled: () => queryClient.isMutating({ mutationKey: [...CONFIGS_KEYS.all, "tags"] }) === 1 ? queryClient.invalidateQueries({ queryKey: CONFIGS_KEYS.all }) : undefined,
  });
}
