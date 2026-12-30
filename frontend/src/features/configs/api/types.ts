export interface ConfigsPayload {
  [harness: string]: {
    managed: boolean;
  hasRecord: boolean;
    keyCount: number;
    driftState: string;
    sourceFile: string;
    capturedAt: string | null;
    preferences: Record<string, unknown>;
    tags: string[];
  };
}

export interface ConfigDiff {
  state: "managed" | "unmanaged" | "drifted";
  /** Which side changed since this device last matched the snapshot. */
  direction?: "incoming" | "outgoing" | "both" | "unknown";
  missing: string[];
  extra: string[];
  changed: string[];
}
