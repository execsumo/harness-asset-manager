import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback, useSyncExternalStore } from "react";
import { fetchJson } from "../../api/http";
import { userReadKey, userReadPath } from "../../api/snapshot";
import { useUserSnapshot } from "../../features/projects/workspace";

export const assetTagKeys = {
  all: ["asset-tags"] as const,
  vocabulary: () => ["asset-tags", "vocabulary"] as const,
};

// Every page shows the shared vocabulary, so it is cached across route changes
// instead of being refetched on each mount. Mutations, Refresh, rename, and window
// focus refresh it; see App's query client and invalidateCapabilityQueries.
export const ASSET_TAG_VOCABULARY_STALE_TIME_MS = 60_000;
const VOCABULARY_RETRY_DELAY_MS = 5_000;

/** Accept only a list of tag strings; anything else is treated as an empty vocabulary. */
function vocabularyFrom(result: { tags?: unknown } | null | undefined): string[] {
  const tags = result?.tags;
  return Array.isArray(tags) ? tags.filter((tag): tag is string => typeof tag === "string") : [];
}

export async function fetchAssetTagVocabulary(snapshot = false): Promise<string[]> {
  return vocabularyFrom(await fetchJson<{ tags?: unknown }>(userReadPath("/asset-tags/", snapshot)));
}

const vocabularyQuery = (snapshot: boolean) => ({
  queryKey: userReadKey(assetTagKeys.vocabulary(), snapshot),
  queryFn: () => fetchAssetTagVocabulary(snapshot),
  staleTime: ASSET_TAG_VOCABULARY_STALE_TIME_MS,
});

const EMPTY_VOCABULARY: string[] = [];

/**
 * The shared vocabulary, from cache when any page already loaded it.
 *
 * useQuery drives fetching, retries and staleness, but the value is read straight
 * from the cache: useQuery defers its re-render by a scheduler tick, and a tag bar
 * should show the vocabulary the moment it lands.
 */
export function useAssetTagVocabulary(): { vocabulary: string[]; refresh: () => void } {
  const queryClient = useQueryClient();
  const query = vocabularyQuery(useUserSnapshot());
  const { refetch } = useQuery({
    ...query,
    // Focus is handled by an explicit window listener in useSharedTagCounts.
    refetchOnWindowFocus: false,
    // Keep retrying while a page shows the bar; a page unmount cancels the retries.
    retry: true,
    retryDelay: VOCABULARY_RETRY_DELAY_MS,
  });
  const subscribe = useCallback(
    (onChange: () => void) => queryClient.getQueryCache().subscribe(onChange),
    [queryClient],
  );
  const vocabulary = useSyncExternalStore(
    subscribe,
    () => queryClient.getQueryData<string[]>(query.queryKey) ?? EMPTY_VOCABULARY,
  );
  const refresh = useCallback(() => { void refetch({ cancelRefetch: false }); }, [refetch]);
  return { vocabulary, refresh };
}

export function prefetchAssetTagVocabulary(queryClient: QueryClient, snapshot = false): Promise<void> {
  return queryClient.prefetchQuery(vocabularyQuery(snapshot));
}

export function invalidateAssetTagVocabulary(queryClient: QueryClient): Promise<void> {
  // Join a refetch already in flight rather than restarting it.
  return queryClient.invalidateQueries({ queryKey: assetTagKeys.vocabulary() }, { cancelRefetch: false });
}
