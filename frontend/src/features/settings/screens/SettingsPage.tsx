import { Archive, Bot, Database, HardDrive } from "lucide-react";
import { useState } from "react";

import { ErrorBanner } from "../../../components/ErrorBanner";
import { LoadingSpinner } from "../../../components/LoadingSpinner";
import { PageHeader } from "../../../components/PageHeader";
import { ToggleSwitch } from "../../../components/ToggleSwitch";
import { useFormatPath } from "../../../lib/paths";
import { ChangeStoreLocationDialog } from "../components/ChangeStoreLocationDialog";
import { SettingsHarnessMaintenanceMatrix } from "../components/SettingsHarnessMaintenanceMatrix";
import { useSettingsCopy } from "../i18n";
import { useSettingsPageController } from "../model/use-settings-page-controller";
import { useDisplayPreferenceMutation, useDisplayPreferences } from "../queries";
import { ProjectsSettingsSection } from "../../projects/public";

export default function SettingsPage() {
  const copy = useSettingsCopy();
  const formatPath = useFormatPath();
  const controller = useSettingsPageController({
    unableToUpdateHarnessSupport: copy.errors.unableToUpdateHarnessSupport,
  });
  const display = useDisplayPreferences();
  const displayMutation = useDisplayPreferenceMutation();
  const [isStoreDialogOpen, setIsStoreDialogOpen] = useState(false);

  const storage = controller.data?.storage;
  const activeStoreDir = storage ? (storage.storeDir ?? storage.dataDir) : "";
  const canChangeStore = storage ? (storage.canChangeStore ?? true) : false;

  return (
    <>
      <div className="page-chrome">
        <PageHeader
          title={copy.title}
          subtitle={copy.subtitle}
        />
      </div>

      {controller.errorMessage ? (
        <ErrorBanner message={controller.errorMessage} onDismiss={() => controller.setErrorMessage("")} />
      ) : null}

      {controller.isPending ? (
        <>
          <div className="panel-state">
            <LoadingSpinner label={copy.loading} />
          </div>
          {/* Projects read their own registry, so they never wait on /settings. */}
          <ProjectsSettingsSection />
        </>
      ) : !controller.data ? (
        <>
          <div className="panel-state">
            <p className="muted-text">{copy.errors.unableToLoad}</p>
          </div>
          <ProjectsSettingsSection />
        </>
      ) : (
        <>
          <section className="settings-section">
            <h2 className="settings-section__heading">{copy.storage.heading}</h2>
            <div className="settings-row">
              <span className="settings-row__icon">
                <Database size={15} />
              </span>
              <div className="settings-row__body">
                <p className="settings-row__title">{copy.storage.storeTitle}</p>
                <p className="settings-row__sub">
                  {canChangeStore
                    ? copy.storage.storeSubtitle
                    : (storage?.changeStoreDisabledReason ?? copy.storage.locationLockedSubtitle)}
                </p>
              </div>
              <div className="settings-row__controls settings-row__controls--inline">
                <span className="settings-path" title={formatPath(activeStoreDir)}>{formatPath(activeStoreDir)}</span>
                <button
                  type="button"
                  className="action-pill"
                  disabled={!canChangeStore}
                  onClick={() => setIsStoreDialogOpen(true)}
                >
                  {copy.storage.changeLocation}
                </button>
              </div>
            </div>
            <div className="settings-row">
              <span className="settings-row__icon">
                <HardDrive size={15} />
              </span>
              <div className="settings-row__body">
                <p className="settings-row__title">{copy.storage.deviceTitle}</p>
                <p className="settings-row__sub">{copy.storage.deviceSubtitle}</p>
              </div>
              <span className="settings-path">{formatPath(controller.data.storage.configDir)}</span>
            </div>
            <div className="settings-row">
              <span className="settings-row__icon">
                <Archive size={15} />
              </span>
              <div className="settings-row__body">
                <p className="settings-row__title">{copy.storage.cacheTitle}</p>
                <p className="settings-row__sub">{copy.storage.cacheSubtitle}</p>
              </div>
              <span className="settings-path">{formatPath(controller.data.storage.marketplaceCachePath)}</span>
            </div>
          </section>

          {isStoreDialogOpen && storage ? (
            <ChangeStoreLocationDialog
              storage={storage}
              onClose={() => setIsStoreDialogOpen(false)}
            />
          ) : null}

          <section className="settings-section">
            <h2 className="settings-section__heading">{copy.display.heading}</h2>
            <div className="settings-row">
              <span className="settings-row__icon">
                <Bot size={15} />
              </span>
              <div className="settings-row__body">
                <p className="settings-row__title">{copy.display.skillAgentTagsTitle}</p>
                <p className="settings-row__sub">{copy.display.skillAgentTagsSubtitle}</p>
              </div>
              <ToggleSwitch
                checked={display.showSkillAgentTags}
                disabled={displayMutation.isPending}
                label=""
                ariaLabel={copy.display.skillAgentTagsTitle}
                onCheckedChange={(checked) =>
                  displayMutation.mutate(
                    { key: "showSkillAgentTags", value: checked },
                    {
                      onError: (error) =>
                        controller.setErrorMessage(error instanceof Error ? error.message : copy.display.unableToUpdate),
                    },
                  )
                }
              />
            </div>
          </section>

          <ProjectsSettingsSection />

          <section className="settings-section">
            <h2 className="settings-section__heading">{copy.harnesses.heading}</h2>
            <SettingsHarnessMaintenanceMatrix
              harnesses={[...controller.data.harnesses].sort((left, right) => Number(right.installed) - Number(left.installed))}
              autoAdoptHarnesses={controller.data.autoAdoptHarnesses ?? {}}
              autoAdoptHarnessOptions={controller.data.autoAdoptHarnessOptions ?? {}}
              harnessCopy={copy.harnesses}
              copy={copy.autoAdopt}
              isAutoAdoptHarnessesPending={controller.isAutoAdoptHarnessesPending}
              isHarnessPending={controller.isHarnessPending}
              onAutoAdoptHarnessToggle={controller.handleAutoAdoptHarnessToggle}
              onHarnessSupportToggle={controller.handleSupportToggle}
              onEnableAllAutoAdopt={controller.handleEnableAllAutoAdopt}
            />
          </section>

        </>
      )}

    </>
  );
}
