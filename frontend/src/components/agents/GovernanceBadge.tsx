import type { GovernanceStatus } from '../../api/types';

const STATUS_BADGE: Record<GovernanceStatus['status'], string> = {
  governed: 'good',
  monitored: 'info',
  ungoverned: 'bad',
  unknown: '',
};

const STATUS_TITLE: Record<GovernanceStatus['status'], string> = {
  governed: 'Every model call in the last 7 days was decided by the control plane',
  monitored: 'Decisions are recorded but not enforced (monitor mode)',
  ungoverned: 'A turn in the last 7 days made model calls the control plane never saw',
  unknown: 'No turns in the last 7 days',
};

/** add-shared-control-plane: an agent's governance status at a glance. */
export default function GovernanceBadge({ status }: { status?: GovernanceStatus | null }) {
  if (!status) return null;
  return (
    <span className={`badge ${STATUS_BADGE[status.status]}`} title={STATUS_TITLE[status.status]}>
      {status.status}
    </span>
  );
}
