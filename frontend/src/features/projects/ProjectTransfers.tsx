import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";

import { errorMessage } from "../../api/http";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useToast } from "../../components/Toast";
import { sameLocator, type ProjectActionRequest } from "./actions";
import { captureProjectRevision, checkProjectUpdates, reconnectProjectSource } from "./api";
import { describeLocator, ProjectActionDialog } from "./ProjectActions";
import {
  projectSlugPattern, projectHarnessLabels, projectKeys, readScopedProjectInventory,
  type ProjectAsset, type ProjectAssetsInventory, type ProjectInventoryLocator, type ProjectInventoryReader, type ProjectRegistry,
} from "./model";
import { readUserTransferSources, transferReviewWriter } from "./transferApi";

type AssetLocator = ProjectAsset["locator"];
type TransferRequest = Extract<ProjectActionRequest, { operation: "install" | "update" | "resync" }>;
type UpdateCheck = Awaited<ReturnType<typeof checkProjectUpdates>>;
type SourceContext = { inventory: ProjectAssetsInventory; registry: ProjectRegistry; readInventory: ProjectInventoryReader };

const slugPattern = projectSlugPattern;
const slugRegex = new RegExp(`^${slugPattern}$`);
const digestRegex = /^sha256:[0-9a-f]{64}$/;
const button = "action-pill action-pill--md";

function useTransferRequest() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const attempt = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => attempt.current?.abort(), []);

  async function run<T>(
    request: (signal: AbortSignal) => Promise<T>, onSuccess: (result: T) => void, fallback: string,
  ) {
    if (attempt.current) return;
    const controller = new AbortController();
    attempt.current = controller;
    setError(undefined);
    setPending(true);
    try {
      const result = await request(controller.signal);
      if (!controller.signal.aborted) onSuccess(result);
    } catch (error) {
      if (!controller.signal.aborted) setError(errorMessage(error, fallback));
    } finally {
      attempt.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  return { run, pending, error, clearError: () => setError(undefined) };
}

/** Install form for one project destination, optionally pre-selecting a User source asset. */
export function ProjectInstallForm({ inventory, registry, readInventory, sourceSlug, onClose }: SourceContext & {
  sourceSlug?: string; onClose: () => void;
}) {
  return <SourceForm inventory={inventory} registry={registry} readInventory={readInventory} onClose={onClose}
    initial={sourceSlug ? { sourceChoice: "user", sourceSlug, destinationSlug: sourceSlug } : undefined} />;
}

const checkLabels = {
  current: "At last check, the mapped source matched the pinned revision.",
  update_available: "Last check found a source update.",
  unavailable: "The mapped source was unavailable at last check.",
  unmapped: "Last check found no local source mapping.",
} satisfies Record<UpdateCheck["sourceStatus"], string>;

export function ProjectPinnedTransfers({ asset, inventory, registry, readInventory }: SourceContext & { asset: ProjectAsset }) {
  const [latestCheck, setLatestCheck] = useState<{ result: UpdateCheck; pin: NonNullable<ProjectAsset["pin"]> }>();
  const [review, setReview] = useState<TransferRequest>();
  const [reconnecting, setReconnecting] = useState(false);
  const check = useTransferRequest();
  const actionTrigger = useRef<HTMLButtonElement | null>(null);
  const reconnectTrigger = useRef<HTMLButtonElement>(null);
  const { locator: destination, pin } = asset;
  if (!pin || asset.localStatus === "invalid" || asset.localStatus === "collision") return null;

  const projectId = inventory.scope.projectId;
  const checked = latestCheck?.pin.sourceId === pin.sourceId && latestCheck.pin.revision === pin.revision
    && latestCheck.pin.installedDigest === pin.installedDigest ? latestCheck.result : undefined;
  const updateReady = checked?.sourceStatus === "update_available" && checked.selectionToken
    && checked.availableRevision && digestRegex.test(checked.availableRevision) && checked.availableRevision !== pin.revision;

  function requestUpdateCheck() {
    if (!pin) return;
    setLatestCheck(undefined);
    void check.run((signal) => checkProjectUpdates(projectId, destination, signal), (result) => {
      if (!sameLocator(result.target, destination)) throw new Error("The update check returned a different project asset.");
      if (result.sourceStatus === "update_available" && (!result.selectionToken || !result.availableRevision
        || !digestRegex.test(result.availableRevision) || result.availableRevision === pin.revision)) {
        throw new Error("The update check did not return a new verified revision.");
      }
      setLatestCheck({ result, pin });
    }, "Could not check the mapped source.");
  }

  return (
    <div className="section-stack" role="group" aria-label={`${destination.slug} transfer actions`}>
      <div className="project-links">
        <button type="button" className={button} disabled={check.pending || reconnecting}
          onClick={requestUpdateCheck}>{check.pending ? "Checking for updates…" : "Check for updates"}</button>
        {updateReady ? <button type="button" className={button} disabled={reconnecting} onClick={(event) => {
          actionTrigger.current = event.currentTarget;
          setReview({
            operation: "update", source: null, destination, revision: checked.availableRevision, selectionToken: checked.selectionToken,
            linkExisting: false,
          });
        }}>Review update</button> : null}
        {asset.resyncAvailable ? <button type="button" className={button} disabled={check.pending || reconnecting}
          onClick={(event) => {
            actionTrigger.current = event.currentTarget;
            setReview({ operation: "resync", source: null, destination, revision: pin.revision, selectionToken: null, linkExisting: false });
          }}>Resync</button> : null}
        <button ref={reconnectTrigger} type="button" className={button} disabled={check.pending} aria-expanded={reconnecting}
          onClick={() => { check.clearError(); setReconnecting(!reconnecting); }}>Reconnect source</button>
      </div>
      {checked ? <p role="status">{checkLabels[checked.sourceStatus]}{updateReady
        ? <> <code className="project-path">{checked.availableRevision}</code></> : null}</p> : null}
      {check.error ? <ErrorBanner message={check.error} /> : null}
      {reconnecting ? <SourceForm inventory={inventory} registry={registry} readInventory={readInventory}
        reconnect={{ destination, pin, onSuccess: () => setLatestCheck(undefined) }}
        onClose={() => { setReconnecting(false); reconnectTrigger.current?.focus(); }} /> : null}
      {review ? <ProjectActionDialog option={review} inventory={inventory} writer={transferReviewWriter}
        projects={registry.projects} expectedSourceId={pin.sourceId} onClose={() => setReview(undefined)}
        restoreFocus={() => actionTrigger.current?.focus()} /> : null}
    </div>
  );
}

type Reconnect = { destination: AssetLocator; pin: NonNullable<ProjectAsset["pin"]>; onSuccess: () => void };

type SourceSelection = { sourceChoice: string; sourceSlug: string; destinationSlug: string };

function SourceForm({ inventory, registry, readInventory, reconnect, initial, onClose }: SourceContext & {
  reconnect?: Reconnect; initial?: SourceSelection; onClose: () => void;
}) {
  const client = useQueryClient();
  const { toast } = useToast();
  const transfer = useTransferRequest();
  const [sourceChoice, setSourceChoice] = useState(initial?.sourceChoice ?? "");
  const [sourceSlug, setSourceSlug] = useState(initial?.sourceSlug ?? "");
  const [destinationSlug, setDestinationSlug] = useState(initial?.destinationSlug ?? "");
  const [confirmed, setConfirmed] = useState(false);
  const [saveAsOrigin, setSaveAsOrigin] = useState(false);
  const [linkExisting, setLinkExisting] = useState(false);
  const [captured, setCaptured] = useState<{ request: TransferRequest; sourceId: string }>();
  const [review, setReview] = useState<typeof captured>();
  const reviewTrigger = useRef<HTMLButtonElement>(null);
  const { scope, family, harness } = inventory;

  const projectSources = new Map<string, { locator: ProjectInventoryLocator; label: string }>(registry.projects.flatMap((project) => project.rootStatus !== "available" ? []
    : registry.targets.filter((target) => target.family === family && project.enabledHarnesses.includes(target.harness)).map((target) => {
      const locator: ProjectInventoryLocator = { scope: { kind: "project", projectId: project.id }, harness: target.harness, family };
      return [`${project.id}:${target.harness}`, {
        locator, label: `${project.name} (${project.root}) / ${projectHarnessLabels[target.harness]}`,
      }] as const;
    })));
  const sourceTarget = projectSources.get(sourceChoice)?.locator;
  const sourceInventory = useQuery({
    queryKey: sourceTarget ? projectKeys.inventory(sourceTarget) : ["project", "source-not-selected"],
    queryFn: ({ signal }) => {
      if (!sourceTarget) throw new Error("Select a project source.");
      return readScopedProjectInventory(readInventory, sourceTarget, signal);
    },
    enabled: Boolean(sourceTarget),
  });
  const userSources = useQuery({
    queryKey: ["project", "user-transfer-sources", scope.projectId, harness, family],
    queryFn: ({ signal }) => readUserTransferSources(scope.projectId, harness, family, signal),
    enabled: sourceChoice === "user",
    retry: false,
  });
  const destination = reconnect?.destination ?? { scope, harness, family, slug: destinationSlug };
  const canLink = !reconnect && inventory.items.some((asset) =>
    sameLocator(asset.locator, destination) && asset.localStatus === "unmanaged" && !asset.pin);
  const candidates = sourceInventory.isSuccess && !sourceInventory.data.recoveryRequired && sourceInventory.data.family !== "configs"
    ? sourceInventory.data.items.filter(({ locator, localStatus }) => !sameLocator(locator, destination)
      && localStatus !== "missing" && localStatus !== "invalid" && localStatus !== "collision") : [];
  const chosenAsset = candidates.find(({ locator }) => locator.slug === sourceSlug);
  const source = chosenAsset?.locator ?? (sourceChoice === "user" && userSources.isSuccess
    ? userSources.data.find(({ slug }) => slug === sourceSlug) : undefined);
  const canCapture = source && slugRegex.test(destinationSlug) && !sameLocator(source, destination)
    && (chosenAsset?.localStatus !== "modified" || saveAsOrigin);
  const canReconnect = source && confirmed;
  const currentCapture = captured && source && captured.request.source && sameLocator(source, captured.request.source)
    ? captured : undefined;

  function resetSelection() {
    setCaptured(undefined);
    setReview(undefined);
    setConfirmed(false);
    transfer.clearError();
  }

  function capture() {
    if (!source || !canCapture) return;
    setCaptured(undefined);
    void transfer.run((signal) => captureProjectRevision(scope.projectId, { source, saveAsOrigin }, signal), (result) => {
      if (!digestRegex.test(result.revision) || !result.selectionToken || !result.sourceId) {
        throw new Error("The source did not return a verified revision selection.");
      }
      setCaptured({
        sourceId: result.sourceId,
        request: {
          operation: "install", destination, source, revision: result.revision, selectionToken: result.selectionToken,
          linkExisting: canLink && linkExisting,
        },
      });
    }, "Could not capture the selected source.");
  }

  function confirmReconnect() {
    if (!reconnect || !source || !canReconnect) return;
    const { pin } = reconnect;
    void transfer.run(async () => {
      try {
        return await reconnectProjectSource(scope.projectId, {
          target: destination, source, verifiedRevision: pin.revision, confirmed: true,
        });
      } finally {
        // A write dispatched before navigation can still finish on the server.
        void client.invalidateQueries({ queryKey: projectKeys.inventory(inventory), exact: true });
      }
    }, (result) => {
      if (!sameLocator(result.target, destination) || result.pin.sourceId !== pin.sourceId
        || result.pin.revision !== pin.revision || result.pin.installedDigest !== pin.installedDigest) {
        throw new Error("The source change could not be confirmed. Check the mapped source before trying again.");
      }
      reconnect.onSuccess();
      toast("Project source reconnected.");
      onClose();
    }, "Could not reconnect the source.");
  }

  return (
    <form className="project-row section-stack" aria-label={reconnect ? "Reconnect project source" : "Install project asset"}
      onSubmit={(event) => { event.preventDefault(); if (reconnect) confirmReconnect(); else capture(); }}>
      <fieldset className="project-editor__fields project-transfer-fields" disabled={transfer.pending}>
        <legend>Source</legend>
        <label className="project-editor__field">Source location
          <select className="text-input" value={sourceChoice} onChange={(event) => {
            setSourceChoice(event.currentTarget.value);
            setSourceSlug("");
            setSaveAsOrigin(false);
            resetSelection();
          }}>
            <option value="">Select a source</option>
            <option value="user">User canonical store / {projectHarnessLabels[harness]}</option>
            {[...projectSources].map(([key, { label }]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        {sourceChoice === "user" ? (
          userSources.isPending ? <p role="status">Loading User source assets…</p> : userSources.isError
            ? <ErrorBanner message={errorMessage(userSources.error, "Could not list User source assets.")} />
            : userSources.data.length ? <label className="project-editor__field">Source asset
              <select className="text-input" value={source ? sourceSlug : ""} required onChange={(event) => {
                setSourceSlug(event.currentTarget.value);
                resetSelection();
              }}>
                <option value="">Select an asset</option>
                {userSources.data.map(({ slug }) => <option key={slug} value={slug}>{slug}</option>)}
              </select>
            </label> : <p role="status">No eligible assets in the User canonical store.</p>
        ) : sourceTarget ? (
          <>
            {sourceInventory.isPending ? <p role="status">Loading source assets…</p> : sourceInventory.isError
              ? <ErrorBanner message={errorMessage(sourceInventory.error, "Could not list source assets.")} />
              : sourceInventory.data.recoveryRequired ? <p role="status">The source checkout requires recovery.</p>
                : candidates.length ? <label className="project-editor__field">Source asset
                  <select className="text-input" value={chosenAsset ? sourceSlug : ""} required onChange={(event) => {
                    setSourceSlug(event.currentTarget.value);
                    setSaveAsOrigin(false);
                    resetSelection();
                  }}>
                    <option value="">Select an asset</option>
                    {candidates.map(({ locator, relativePath }) => <option key={locator.slug} value={locator.slug}>
                      {locator.slug} · {relativePath}
                    </option>)}
                  </select>
                </label> : <p role="status">No eligible assets in this source checkout.</p>}
          </>
        ) : null}
        {!reconnect && chosenAsset?.localStatus === "modified" ? <label className="project-editor__check">
          <input type="checkbox" checked={saveAsOrigin} onChange={(event) => {
            setSaveAsOrigin(event.currentTarget.checked);
            resetSelection();
          }} /> Save the modified project asset as a new origin
        </label> : null}
        {reconnect ? (
          <>
            <dl className="project-facts">
              {source ? <div><dt>Candidate source</dt><dd>{describeLocator(source, registry.projects, true)}</dd></div> : null}
              <div><dt>Destination</dt><dd>{describeLocator(destination, registry.projects, true)}</dd></div>
              <div><dt>Revision the source must match</dt><dd><code>{reconnect.pin.revision}</code></dd></div>
            </dl>
            <label className="project-editor__check">
              <input type="checkbox" disabled={!source} checked={confirmed} onChange={(event) => setConfirmed(event.currentTarget.checked)} />
              Use this source for future updates if it matches the pinned revision
            </label>
          </>
        ) : <>
          <label className="project-editor__field">Destination slug
            <input className="text-input" type="text" value={destinationSlug} maxLength={128} pattern={slugPattern} required
              onChange={(event) => {
                setDestinationSlug(event.currentTarget.value);
                setLinkExisting(false);
                resetSelection();
              }} />
          </label>
          {canLink ? <label className="project-editor__check">
            <input type="checkbox" checked={linkExisting} onChange={(event) => {
              setLinkExisting(event.currentTarget.checked);
              resetSelection();
            }} />
            Link the existing files if they exactly match the captured revision
          </label> : null}
        </>}
      </fieldset>
      {currentCapture ? <p role="status">Captured revision <code className="project-path">{currentCapture.request.revision}</code></p> : null}
      {transfer.error ? <ErrorBanner message={transfer.error} /> : null}
      <div className="project-links">
        <button type="button" className={button} disabled={Boolean(reconnect && transfer.pending)} onClick={onClose}>Cancel</button>
        <button type="submit" className={button} disabled={transfer.pending || !(reconnect ? canReconnect : canCapture)}>
          {reconnect ? (transfer.pending ? "Reconnecting…" : "Verify and reconnect")
            : (transfer.pending ? "Capturing…" : "Capture revision")}
        </button>
        {currentCapture ? <button ref={reviewTrigger} type="button" className={`${button} action-pill--accent`}
          disabled={transfer.pending} onClick={() => setReview(currentCapture)}>
          {currentCapture.request.linkExisting ? "Review link" : "Review install"}
        </button> : null}
      </div>
      {review ? <ProjectActionDialog option={review.request} inventory={inventory}
        writer={transferReviewWriter} projects={registry.projects} expectedSourceId={review.sourceId}
        onClose={() => setReview(undefined)} restoreFocus={() => reviewTrigger.current?.focus()} /> : null}
    </form>
  );
}
