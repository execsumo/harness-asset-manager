import { useState } from "react";

import { useFormatPath } from "../../../lib/paths";
import { useSettingsCopy } from "../i18n";
import { useConfirmStoreLocationMutation, useSettingsQuery } from "../queries";
import { ChangeStoreLocationDialog } from "./ChangeStoreLocationDialog";

export function StoreSetupBanner() {
  const copy = useSettingsCopy().storage.setup;
  const formatPath = useFormatPath();
  const storage = useSettingsQuery().data?.storage;
  const confirmMutation = useConfirmStoreLocationMutation();
  const [dialogOpen, setDialogOpen] = useState(false);

  if (!storage?.needsStoreSetup) {
    return null;
  }

  return (
    <>
      <div className="bootstrap-banner" role="region" aria-label={copy.title}>
        <div className="bootstrap-banner__content">
          <span className="bootstrap-banner__text">
            <strong>{copy.title}:</strong> {copy.body(formatPath(storage.storeDir))}
          </span>
        </div>
        <div className="bootstrap-banner__actions">
          <button
            type="button"
            className="action-pill action-pill--primary"
            disabled={confirmMutation.isPending}
            onClick={() => confirmMutation.mutate()}
          >
            {copy.keep}
          </button>
          <button type="button" className="action-pill" onClick={() => setDialogOpen(true)}>
            {copy.choose}
          </button>
        </div>
      </div>

      {dialogOpen ? (
        <ChangeStoreLocationDialog storage={storage} onClose={() => setDialogOpen(false)} />
      ) : null}
    </>
  );
}
