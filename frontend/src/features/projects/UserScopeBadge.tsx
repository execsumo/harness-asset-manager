import { StatusBadge } from "../../components/ui/StatusBadge";
import { useProjectContext } from "./workspace";

export function UserScopeBadge({ destination = false }: { destination?: boolean }) {
  return useProjectContext()
    ? <StatusBadge label={destination ? "Destination: User" : "User"} tone="muted" />
    : null;
}
