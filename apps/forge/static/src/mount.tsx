import { view } from '@forge/bridge';
import { StrictMode, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';

import './style.css';

/** Render a view and follow Jira's light or dark theme. */
export function mount(content: ReactNode): void {
  void view.theme.enable();
  createRoot(document.getElementById('root')!).render(<StrictMode>{content}</StrictMode>);
}
