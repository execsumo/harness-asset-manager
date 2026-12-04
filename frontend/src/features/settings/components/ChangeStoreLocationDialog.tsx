import * as Dialog from "@radix-ui/react-dialog";
import { useState, type FormEvent } from "react";

import { errorMessage } from "../../../api/http";
import { useToast } from "../../../components/Toast";
import { useFormatPath } from "../../../lib/paths";
import type { SettingsStorage } from "../api/types";
import { useSettingsCopy } from "../i18n";
import { useRelocateStoreMutation } from "../queries";

interface ChangeStoreLocationDialogProps {
  storage: SettingsStorage;
  onClose: () => void;
}

export function ChangeStoreLocationDialog({
  storage,
  onClose,
}: ChangeStoreLocationDialogProps) {
  const copy = useSettingsCopy();
  const dialogCopy = copy.storage.dialog;
  const formatPath = useFormatPath();
  const { toast } = useToast();
  const mutation = useRelocateStoreMutation();

  const currentStoreDir = storage.storeDir ?? storage.dataDir;
  const defaultStoreDir = storage.defaultStoreDir ?? storage.dataDir;
  const isCustomStore = storage.isCustomStore ?? false;

  const [mode, setMode] = useState<"move" | "use">("move");
  const [path, setPath] = useState("");
  const [create, setCreate] = useState(false);
  const [error, setError] = useState("");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = path.trim();
    if (!trimmed) return;
    setError("");
    try {
      const result = await mutation.mutateAsync({
        mode,
        path: trimmed,
        create: mode === "use" ? create : false,
      });
      const formattedDest = formatPath(result.storeDir);
      if (result.mode === "move") {
        toast(
          result.warnings.length > 0
            ? dialogCopy.movedToastWarning(formattedDest, result.warnings[0])
            : dialogCopy.movedToast(formattedDest, result.repointedLinks),
        );
      } else {
        toast(dialogCopy.switchedToast(formattedDest, result.bootstrapLinkableCount));
      }
      onClose();
    } catch (err) {
      setError(errorMessage(err, dialogCopy.unableToRelocate));
    }
  }

  return (
    <Dialog.Root
      open
      onOpenChange={(open) => {
        if (!open && !mutation.isPending) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content
          className="dialog-content store-dialog"
          onInteractOutside={(event) => {
            if (mutation.isPending) event.preventDefault();
          }}
        >
          <Dialog.Title className="dialog-title">{dialogCopy.title}</Dialog.Title>
          <Dialog.Description className="dialog-description">
            {dialogCopy.description}
          </Dialog.Description>
          <p className="store-dialog__current">
            <span>{dialogCopy.currentPrefix}</span>{" "}
            <code className="settings-path">{formatPath(currentStoreDir)}</code>
          </p>

          <form className="store-dialog__form" onSubmit={(event) => void handleSubmit(event)}>
            <fieldset className="store-dialog__modes" disabled={mutation.isPending}>
              <legend className="form-field__label">{dialogCopy.modeLegend}</legend>
              <label className="store-dialog__mode" data-selected={mode === "move" || undefined}>
                <input
                  type="radio"
                  name="store-relocate-mode"
                  value="move"
                  checked={mode === "move"}
                  onChange={() => {
                    setMode("move");
                    setError("");
                  }}
                />
                <span className="store-dialog__mode-copy">
                  <span className="store-dialog__mode-title">{dialogCopy.moveLabel}</span>
                  <span className="store-dialog__mode-hint">{dialogCopy.moveHint}</span>
                </span>
              </label>
              <label className="store-dialog__mode" data-selected={mode === "use" || undefined}>
                <input
                  type="radio"
                  name="store-relocate-mode"
                  value="use"
                  checked={mode === "use"}
                  onChange={() => {
                    setMode("use");
                    setError("");
                  }}
                />
                <span className="store-dialog__mode-copy">
                  <span className="store-dialog__mode-title">{dialogCopy.useLabel}</span>
                  <span className="store-dialog__mode-hint">{dialogCopy.useHint}</span>
                </span>
              </label>
            </fieldset>

            <div className="form-field">
              <div className="store-dialog__field-head">
                <label className="form-field__label" htmlFor="store-location-input">
                  {dialogCopy.pathLabel}
                </label>
                {isCustomStore ? (
                  <button
                    type="button"
                    className="action-pill"
                    disabled={mutation.isPending}
                    onClick={() => {
                      setPath(formatPath(defaultStoreDir));
                      setError("");
                    }}
                  >
                    {dialogCopy.useDefault}
                  </button>
                ) : null}
              </div>
              <input
                id="store-location-input"
                className="form-field__input"
                value={path}
                placeholder={dialogCopy.pathPlaceholder}
                disabled={mutation.isPending}
                onChange={(event) => setPath(event.target.value)}
                autoFocus
              />
            </div>

            {mode === "use" ? (
              <label className="store-dialog__checkbox">
                <input
                  type="checkbox"
                  checked={create}
                  disabled={mutation.isPending}
                  onChange={(event) => setCreate(event.currentTarget.checked)}
                />
                <span>{dialogCopy.createLabel}</span>
              </label>
            ) : null}

            {error ? (
              <p className="dialog-error" role="alert">
                {error}
              </p>
            ) : null}

            <div className="dialog-actions">
              <button
                type="button"
                className="btn"
                disabled={mutation.isPending}
                onClick={onClose}
              >
                {dialogCopy.cancel}
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={mutation.isPending || !path.trim()}
              >
                {mutation.isPending
                  ? dialogCopy.pending
                  : mode === "move"
                    ? dialogCopy.submitMove
                    : dialogCopy.submitUse}
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
