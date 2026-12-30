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
  return useQuery({
    queryKey: CONFIGS_KEYS.list(),
    queryFn: ({ signal }) => fetchJson<ConfigsPayload>("/configs/", { signal }),
    refetchInterval: CONFIGS_REFETCH_INTERVAL_MS,
  });
}

export async function invalidateConfigsQueries(queryClient: QueryClient): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: CONFIGS_KEYS.all });
}

export function useConfigDiffMutation() {
  return useMutation({
    mutationFn: async (harness: string) => fetchJson<ConfigDiff>(`/configs/${encodeURIComponent(harness)}/diff`),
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
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (harness: string) => postJson(`/configs/${encodeURIComponent(harness)}/restore`),
    onSettled: settleInvalidate(queryClient, invalidateConfigsQueries),
  });
}

export function useCaptureConfigsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ explicit, harness }: { explicit: boolean; harness?: string }) =>
      postJson<{ skipped: string[] }>(`/configs/capture?explicit=${explicit}${harness ? `&harness=${encodeURIComponent(harness)}` : ""}`),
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
