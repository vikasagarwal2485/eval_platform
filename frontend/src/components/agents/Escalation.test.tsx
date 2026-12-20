/** add-human-handoff-ledger 7.2: the escalation block on the agent's Harness (hosted) and Governance (external)
 * tabs. */
import { screen } from '@testing-library/react';
import { mockApi, renderApp } from '../../test/utils';
import { EscalationBlock } from './Escalation';

afterEach(() => vi.unstubAllGlobals());

const DESTS = [
  {
    id: 'billing-support',
    channel: 'ticket',
    max_classification: 'confidential',
    unredacted: ['person', 'email'],
    delivery: 'helpdesk.create_ticket',
    description: 'Billing team queue',
    token: null,
  },
];
const ESC = {
  destinations: ['billing-support'],
  release: ['email'],
  fallback_reply: 'Sorry, try later.',
};

it('shows a hosted agent’s escalation, delivered by the platform', async () => {
  mockApi({ 'GET /harness/org-policy/destinations': DESTS });
  renderApp(<EscalationBlock escalation={{ ...ESC, tool: true }} runtime="hosted" />);
  const block = screen.getByRole('region', { name: 'Human hand-off' });
  expect(await screen.findByText('billing-support (ticket)')).toBeInTheDocument();
  expect(block).toHaveTextContent('email, where the destination allows it');
  expect(block).toHaveTextContent('by the platform');
  expect(block).toHaveTextContent('handoff_to_human');
  expect(block).toHaveTextContent('Sorry, try later.');
});

it('labels an external agent’s delivery as reported by the agent', () => {
  mockApi({ 'GET /harness/org-policy/destinations': DESTS });
  renderApp(
    <EscalationBlock escalation={{ destinations: ['billing-support'] }} runtime="external" />,
  );
  const block = screen.getByRole('region', { name: 'Human hand-off' });
  expect(block).toHaveTextContent('reported by the agent');
  expect(block).toHaveTextContent('nothing - every personal-data type is redacted');
  expect(block).not.toHaveTextContent('handoff_to_human');
});

it('says when an agent cannot hand off at all', () => {
  mockApi({ 'GET /harness/org-policy/destinations': [] });
  renderApp(<EscalationBlock escalation={null} runtime="hosted" />);
  expect(screen.getByRole('region', { name: 'Human hand-off' })).toHaveTextContent(
    'cannot hand a conversation to a person',
  );
});
