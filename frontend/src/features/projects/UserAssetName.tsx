import { OverflowTooltipText } from "../../components/ui/OverflowTooltipText";
import { useProjectContext } from "./workspace";

export function UserAssetName({ name, onOpen }: { name: string; onOpen: () => void }) {
  const projectId = useProjectContext();
  const label = <OverflowTooltipText as="span" className="matrix-table__name-text">{name}</OverflowTooltipText>;
  return projectId ? (
    <button type="button" className="project-asset-link" aria-label={`Open User ${name}`}
      onClick={(event) => { event.stopPropagation(); onOpen(); }}>{label}</button>
  ) : label;
}
