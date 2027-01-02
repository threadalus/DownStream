import type { DocumentVisibilityLike } from './live';

export class FakeVisibilityDocument implements DocumentVisibilityLike {
  hidden = false;
  private readonly listeners = new Set<() => void>();

  addEventListener(_type: 'visibilitychange', listener: () => void): void {
    this.listeners.add(listener);
  }

  removeEventListener(_type: 'visibilitychange', listener: () => void): void {
    this.listeners.delete(listener);
  }

  setHidden(next: boolean): void {
    this.hidden = next;
    for (const listener of [...this.listeners]) {
      listener();
    }
  }
}
