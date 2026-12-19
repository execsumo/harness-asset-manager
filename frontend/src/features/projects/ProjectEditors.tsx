import * as Dialog from "@radix-ui/react-dialog";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { ApiError, errorMessage } from "../../api/http";
import { ConfirmActionDialog } from "../../components/ConfirmActionDialog";
import { DetailHeader } from "../../components/detail/DetailHeader";
import { DocumentSection } from "../../components/detail/editing/DocumentSection";
import { ErrorBanner } from "../../components/ErrorBanner";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import { StatusBadge } from "../../components/ui/StatusBadge";
import {
  isProjectRemote, PROJECT_REMOTE_MESSAGE, readProjectDocument, readProjectPreferences,
  writeProjectDocument, writeProjectPreferences, type ProjectDocumentLocator, type ProjectPreferences, type ProjectPreferencesLocator,
} from "./api";
import {
  projectFamilies, projectHarnessLabels, projectKeys, projectLocationRevision, projectSlugPattern,
  type Project, type ProjectInventoryLocator, type ProjectTarget,
} from "./model";

export function ProjectDetailSheet({ title, project, target, onClose, restoreFocus, children }: {
  title: string;
  project: Project;
  target: Pick<ProjectTarget, "harness">;
  onClose: () => void;
  restoreFocus: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="detail-sheet skill-detail-modal project-editor"
          onCloseAutoFocus={(event) => { event.preventDefault(); restoreFocus(); }}>
          <Dialog.Title className="u-visually-hidden">{title} · Project</Dialog.Title>
          <Dialog.Description className="u-visually-hidden">{project.name}, {projectHarnessLabels[target.harness]}</Dialog.Description>
          <DetailHeader title={<h2 className="skill-detail__title-text">{title}</h2>} onClose={onClose}
            meta={<><StatusBadge label="Project" tone="neutral" /><span>{project.name} · {projectHarnessLabels[target.harness]}</span></>} />
          <div className="project-detail-body section-stack">{children}</div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function EditDestination({ project, relativePath }: { project: Project; relativePath: string }) {
  return <span className="project-destination">Destination: Project · {project.name} · <code className="project-path">{project.root}/{relativePath}</code></span>;
}

function ProjectEditReadError({ error, retry }: { error: unknown; retry: () => void }) {
  return (
    <div className="section-stack">
      <ErrorBanner message={isProjectRemote(error) ? PROJECT_REMOTE_MESSAGE : errorMessage(error, "Could not open the project file.")} />
      <div><button type="button" className="action-pill action-pill--md" onClick={retry}>Try again</button></div>
    </div>
  );
}

function useProjectSave(locator: ProjectInventoryLocator, slug?: string) {
  const client = useQueryClient();
  const active = useRef(true);
  const pending = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const [saved, setSaved] = useState(false);
  const [stale, setStale] = useState(false);

  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  async function save<Result>(request: () => Promise<Result>, onSaved: (result: Result) => void) {
    if (pending.current || stale) return;
    pending.current = true;
    setSaving(true);
    setError(undefined);
    setSaved(false);
    try {
      const result = await request();
      // Location, family and harness come from the reviewed destination, even if its editor has closed.
      void client.invalidateQueries({ queryKey: projectKeys.inventory(locator), exact: true });
      const detailKey = projectKeys.edit(locator, slug);
      void client.invalidateQueries({ queryKey: detailKey, exact: true });
      if (active.current) {
        onSaved(result);
        setSaved(true);
      }
    } catch (cause) {
      if (!active.current) return;
      const conflict = cause instanceof ApiError && [404, 409, 412].includes(cause.status);
      setStale(conflict);
      setError(conflict
        ? `${cause.message} Open a fresh review for this destination.`
        : isProjectRemote(cause) ? PROJECT_REMOTE_MESSAGE : errorMessage(cause, "Could not save the project change."));
    } finally {
      pending.current = false;
      if (active.current) setSaving(false);
    }
  }

  return { save, saving, error, saved, stale };
}

export function ProjectDocumentDetail({ project, locator, relativePath, editable }: {
  project: Project;
  locator: ProjectDocumentLocator;
  relativePath: string;
  editable: boolean;
}) {
  const query = useQuery({
    queryKey: projectKeys.edit(locator, locator.slug),
    queryFn: ({ signal }) => readProjectDocument(locator, relativePath, signal),
    refetchOnWindowFocus: false,
  });

  return (
    <>
      <span className="project-destination">Project file: <code className="project-path">{project.root}/{relativePath}</code></span>
      {query.isError ? <ProjectEditReadError error={query.error} retry={() => void query.refetch()} />
        : query.isPending ? <RouteLoadingPanel label="Loading project document…" />
          : <DocumentEditor project={project} locator={locator} relativePath={relativePath}
              content={query.data.content} digest={query.data.digest} editable={editable} />}
    </>
  );
}

function DocumentEditor({ project, locator, relativePath, content, digest, editable, onCreated, locationRevision }: {
  project: Project;
  locator: ProjectDocumentLocator;
  relativePath: string;
  content: string;
  digest: string | null;
  editable: boolean;
  onCreated?: () => void;
  locationRevision?: number;
}) {
  const [baseline, setBaseline] = useState({ content, digest });
  const [draft, setDraft] = useState(content);
  const [review, setReview] = useState<string>();
  const write = useProjectSave(locator, locator.slug);
  const creating = baseline.digest === null;
  const dirty = creating || draft !== baseline.content;
  const currentDocument = creating || baseline.digest === digest;
  const canSave = editable && !write.stale && currentDocument;

  return (
    <>
      {editable && !creating && !currentDocument ? (
        <ErrorBanner message="This project file changed since the editor opened. Open a fresh review for this destination." />
      ) : null}
      {write.error && review === undefined ? <ErrorBanner message={write.error} /> : null}
      {write.saved ? <p role="status">Project file saved.</p> : null}
      <DocumentSection bodyLabel="Source" bodyPlaceholder="Markdown source…" editFrontmatter={null}
        previewContent={<pre className="project-preview-diff">{baseline.content}</pre>} editable={editable}
        bodyValue={draft} onBodyChange={setDraft} isDirty={dirty} isSaving={write.saving}
        saveDisabled={!canSave || (creating && !draft.trim())}
        saveLabel={creating ? "Review Project creation" : "Review Project changes"}
        onSave={() => setReview(draft)} onCancel={() => creating ? onCreated?.() : setDraft(baseline.content)} />
      <ConfirmActionDialog open={review !== undefined} title={creating ? "Create Project file?" : "Save Project file?"}
        description={<EditDestination project={project} relativePath={relativePath} />}
        note={<div className="section-stack">
          {baseline.content && !creating ? <details><summary>Previous source</summary><pre className="project-preview-diff">{baseline.content}</pre></details> : null}
          <pre className="project-preview-diff" aria-label="Proposed source">{review}</pre>
          {write.error ? <ErrorBanner message={write.error} /> : null}
        </div>}
        confirmLabel={creating ? "Create in Project" : "Save to Project"} confirmTone="primary"
        pendingLabel="Saving Project file…" isPending={write.saving} confirmDisabled={!canSave}
        onOpenChange={(open) => { if (!open) setReview(undefined); }}
        onConfirm={async () => {
          if (review === undefined || !canSave) return;
          const expected = baseline.digest === null
            ? { expectedDigest: null, expectedLocationRevision: locationRevision ?? 0 } as const
            : { expectedDigest: baseline.digest };
          await write.save(() => writeProjectDocument(locator, relativePath, review, expected), (result) => {
            setBaseline({ content: result.content, digest: result.digest });
            setDraft(result.content);
            setReview(undefined);
            onCreated?.();
          });
        }} />
    </>
  );
}

const validSlug = new RegExp(`^${projectSlugPattern}$`);

export function projectDocumentPath(target: ProjectTarget, slug: string): string {
  const path = target.pathTemplate.replace("{slug}", slug);
  return target.family === "skills" ? `${path}/SKILL.md` : path;
}

export function CreateProjectDocument({ project, locator, target, existingSlugs, onClose }: {
  project: Project;
  locator: ProjectInventoryLocator & { family: ProjectDocumentLocator["family"] };
  target: ProjectTarget;
  existingSlugs: ReadonlySet<string>;
  onClose: () => void;
}) {
  const [slug, setSlug] = useState("");
  const [selectedSlug, setSelectedSlug] = useState<string>();
  const [locationRevision] = useState(() => projectLocationRevision(project));
  const allowed = validSlug.test(slug) && !existingSlugs.has(slug);

  if (selectedSlug) {
    const relativePath = projectDocumentPath(target, selectedSlug);
    return <>
      <EditDestination project={project} relativePath={relativePath} />
      <DocumentEditor project={project} locator={{ ...locator, slug: selectedSlug }} relativePath={relativePath}
        content={locator.family === "skills" ? `---\nname: ${selectedSlug}\ndescription: Describe this skill.\n---\n\n` : ""}
        digest={null} editable={locationRevision === projectLocationRevision(project)} locationRevision={locationRevision} onCreated={onClose} />
    </>;
  }

  return (
    <form className="section-stack" onSubmit={(event) => { event.preventDefault(); if (allowed) setSelectedSlug(slug); }}>
      <EditDestination project={project} relativePath={projectDocumentPath(target, validSlug.test(slug) ? slug : "{slug}")} />
      <label className="project-editor__field">Slug
        <input className="text-input" value={slug} pattern={projectSlugPattern} required maxLength={128}
          onChange={(event) => setSlug(event.currentTarget.value)} />
      </label>
      {existingSlugs.has(slug) ? <ErrorBanner message="This slug already has a Project row for the selected harness." /> : null}
      <div><button type="submit" className="action-pill action-pill--md" disabled={!allowed}>
        Edit {projectFamilies[locator.family].label.toLowerCase()} source
      </button></div>
    </form>
  );
}

export function ProjectPreferencesDetail({ project, locator, target, editable }: {
  project: Project;
  locator: ProjectPreferencesLocator;
  target: ProjectTarget;
  editable: boolean;
}) {
  const query = useQuery({
    queryKey: projectKeys.edit(locator),
    queryFn: ({ signal }) => readProjectPreferences(locator, signal),
    refetchOnWindowFocus: false,
  });

  return (
    <>
      <EditDestination project={project} relativePath={target.pathTemplate} />
      {query.isError ? <ProjectEditReadError error={query.error} retry={() => void query.refetch()} />
        : query.isPending ? <RouteLoadingPanel label="Loading project preferences…" />
          : <PreferencesEditor project={project} locator={locator} target={target} current={query.data} editable={editable} />}
    </>
  );
}

type PreferenceValues = ProjectPreferences["values"];
const preferenceKeys = ["showTurnDuration", "spinnerTipsEnabled"] as const;

function PreferencesEditor({ project, locator, target, current, editable }: {
  project: Project;
  locator: ProjectPreferencesLocator;
  target: ProjectTarget;
  current: ProjectPreferences;
  editable: boolean;
}) {
  const [baseline, setBaseline] = useState(current);
  const [locationRevision] = useState(() => projectLocationRevision(project));
  const [draft, setDraft] = useState<PreferenceValues>({});
  const [review, setReview] = useState(false);
  const write = useProjectSave(locator);
  const keys = preferenceKeys.filter((key) => target.preferenceKeys.includes(key));
  const changes: PreferenceValues = {};
  for (const key of keys) {
    if (typeof draft[key] === "boolean" && draft[key] !== baseline.values[key]) changes[key] = draft[key];
  }
  const changed = keys.filter((key) => typeof changes[key] === "boolean");
  const sameFile = baseline.digest === current.digest && locationRevision === projectLocationRevision(project);
  const show = (value: boolean | undefined) => value === undefined ? "Not set" : String(value);

  return (
    <>
      {!sameFile ? <ErrorBanner message="Project settings changed since the editor opened. Open a fresh review for this destination." /> : null}
      {write.error && !review ? <ErrorBanner message={write.error} /> : null}
      {write.saved ? <p role="status">Project preferences saved.</p> : null}
      <dl className="project-facts">
        {keys.map((key) => (
          <div key={key}>
            <dt><code>{key}</code></dt>
            <dd>{editable ? (
              <select className="text-input" aria-label={key} disabled={write.saving}
                value={draft[key] === undefined ? "" : String(draft[key])}
                onChange={(event) => {
                  const value = event.currentTarget.value;
                  setDraft((previous) => ({ ...previous, [key]: value === "" ? undefined : value === "true" }));
                }}>
                <option value="">{show(baseline.values[key])} (current)</option>
                <option value="true">true</option>
                <option value="false">false</option>
              </select>
            ) : show(baseline.values[key])}</dd>
          </div>
        ))}
      </dl>
      {editable ? <div><button type="button" className="action-pill action-pill--md action-pill--accent"
        disabled={!changed.length || !sameFile || write.stale || write.saving} onClick={() => setReview(true)}>Review Project preferences</button></div> : null}
      <ConfirmActionDialog open={review} onOpenChange={setReview} title="Save Project preferences?"
        description={<EditDestination project={project} relativePath={target.pathTemplate} />}
        note={<div className="section-stack">
          <ul>{changed.map((key) => <li key={key}><code>{key}</code> {show(baseline.values[key])} → {show(changes[key])}</li>)}</ul>
          {write.error ? <ErrorBanner message={write.error} /> : null}
        </div>}
        confirmLabel="Save to Project" confirmTone="primary" pendingLabel="Saving Project preferences…"
        isPending={write.saving} confirmDisabled={!editable || !sameFile || !changed.length || write.stale}
        onConfirm={async () => {
          if (!review || !sameFile || !changed.length || !editable) return;
          const expected = baseline.digest === null
            ? { expectedDigest: null, expectedLocationRevision: locationRevision } as const
            : { expectedDigest: baseline.digest };
          await write.save(() => writeProjectPreferences(locator, changes, expected), (result) => {
            setBaseline(result);
            setDraft({});
            setReview(false);
          });
        }} />
    </>
  );
}
