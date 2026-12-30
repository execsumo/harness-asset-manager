import { fetchJson, postJson, putJson } from "../../../api/http";
import type {
  RelocateStoreRequest,
  RelocateStoreResponse,
  SetHarnessSupportRequest,
  SettingsData,
} from "./types";

export async function fetchSettings(): Promise<SettingsData> {
  return fetchJson<SettingsData>("/settings");
}

export async function updateHarnessSupport(harness: string, enabled: boolean): Promise<{ ok: boolean; enabled: boolean }> {
  const body: SetHarnessSupportRequest = { enabled };
  return putJson<{ ok: boolean; enabled: boolean }>(
    `/settings/harnesses/${encodeURIComponent(harness)}/support`,
    body,
  );
}

export async function updateAutoAdopt(
  family: string,
  enabled: boolean,
): Promise<{ ok: boolean; autoAdopt: Record<string, boolean> }> {
  const body = { enabled };
  return putJson<{ ok: boolean; autoAdopt: Record<string, boolean> }>(
    `/settings/auto-adopt/${encodeURIComponent(family)}`,
    body,
  );
}

export async function updateAutoAdoptHarnesses(
  family: string,
  harnesses: string[],
): Promise<{ ok: boolean; autoAdoptHarnesses: Record<string, string[]> }> {
  return putJson<{ ok: boolean; autoAdoptHarnesses: Record<string, string[]> }>(
    `/settings/auto-adopt/${encodeURIComponent(family)}/harnesses`,
    { harnesses },
  );
}

export type DisplayPreferences = SettingsData["display"];

export async function updateDisplayPreference(
  key: keyof NonNullable<DisplayPreferences>,
  value: boolean,
): Promise<{ ok: boolean; display: NonNullable<DisplayPreferences> }> {
  return putJson<{ ok: boolean; display: NonNullable<DisplayPreferences> }>(
    `/settings/display/${encodeURIComponent(key)}`,
    { value },
  );
}

export async function confirmStoreLocation(): Promise<void> {
  await postJson("/settings/store/confirm");
}

export async function relocateStore(
  body: RelocateStoreRequest,
): Promise<RelocateStoreResponse> {
  return putJson<RelocateStoreResponse>("/settings/store", body);
}
