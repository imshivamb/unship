/** The issue panel: the retirement that this Jira issue tracks. */
import { mount } from './mount';
import { RetirementDetail } from './parts';

mount(
  <main className="panel">
    <RetirementDetail />
  </main>,
);
