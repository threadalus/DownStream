import { memo, type MouseEvent } from 'react';
import { Icon, ServiceLogos, posterHue, type ServiceNameResolver } from '../../ui/index';
import { LibraryPoster } from './LibraryPoster';
import type { LibraryKind, LibraryViewMode } from './libraryState';

/** Plain values, so a title draws again only when something it shows has changed. */
export interface LibraryItemProps {
  readonly kind: LibraryKind;
  readonly view: LibraryViewMode;
  readonly itemKey: string;
  readonly title: string;
  readonly poster: string | null | undefined;
  /** Draws the poster in the first frame. A lazy one waits for the layout, so its place stays blank until the next. */
  readonly eager: boolean;
  readonly dateLabel: string;
  readonly tileLine: string;
  readonly tileNote: string;
  readonly rowLine: string;
  readonly tone: 'default' | 'ok' | 'warn' | 'bad';
  readonly tileStatus: string;
  readonly rowStatus: string;
  /** Service tags, joined with commas. */
  readonly services: string;
  readonly selected: boolean;
  readonly showSelection: boolean;
  readonly svc: ServiceNameResolver;
  readonly observe: ((item: HTMLElement | null) => (() => void) | undefined) | undefined;
  readonly onOpen: (key: string) => void;
  readonly onChoose: (key: string) => void;
  readonly onToggleSelected: (key: string) => void;
  readonly onMenu: (event: MouseEvent<HTMLElement>, key: string, title: string) => void;
}

function initials(title: string): string {
  return title
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0] ?? '')
    .join('')
    .toUpperCase();
}

function PickButton({ itemKey, title, selected, onToggleSelected }: Pick<LibraryItemProps, 'itemKey' | 'title' | 'selected' | 'onToggleSelected'>) {
  return (
    <button
      type="button"
      className={selected ? 'lib-pick active' : 'lib-pick'}
      aria-pressed={selected}
      aria-label={`${selected ? 'Deselect' : 'Select'} ${title}`}
      onClick={() => {
        onToggleSelected(itemKey);
      }}
    >
      {selected ? <Icon name="check" /> : <span className="lib-pick-ring" />}
    </button>
  );
}

export const LibraryItem = memo(function LibraryItem({
  kind,
  view,
  itemKey,
  title,
  poster,
  eager,
  dateLabel,
  tileLine,
  tileNote,
  rowLine,
  tone,
  tileStatus,
  rowStatus,
  services,
  selected,
  showSelection,
  svc,
  observe,
  onOpen,
  onChoose,
  onToggleSelected,
  onMenu,
}: LibraryItemProps) {
  const href = `#/${kind}/${itemKey}`;
  const logos = services ? <ServiceLogos tags={services.split(',')} resolveServiceName={svc} /> : null;
  const pick = showSelection
    ? <PickButton itemKey={itemKey} title={title} selected={selected} onToggleSelected={onToggleSelected} />
    : null;
  const openMenu = (event: MouseEvent<HTMLElement>) => {
    onMenu(event, itemKey, title);
  };
  const choose = () => {
    onChoose(itemKey);
  };
  const open = (event: MouseEvent<HTMLAnchorElement>) => {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    onOpen(itemKey);
  };

  if (view === 'grid') {
    return (
      <article
        ref={observe}
        data-item-key={itemKey}
        className={selected ? 'lib-tile selected' : 'lib-tile'}
        onContextMenu={openMenu}
      >
        <a className="lib-open" href={href} onClick={open}>
          <span
            className={poster ? 'lib-poster' : 'lib-poster faux'}
            data-hue={poster ? undefined : posterHue(itemKey)}
            aria-hidden="true"
          >
            {poster ? (
              <LibraryPoster src={poster} eager={eager} />
            ) : (
              <span className="lib-poster-initials">{initials(title)}</span>
            )}
          </span>
          <b className="lib-tile-title" title={title}>{title}</b>
          {tileLine ? <small className="lib-tile-sub">{tileLine}</small> : null}
          {tileNote ? <small className="lib-tile-sub">{tileNote}</small> : null}
        </a>

        <div className="lib-meta">
          <span className={`lib-status-pill ${tone}`}>
            {tone === 'ok' ? <Icon name="check" /> : null}
            <span>{tileStatus}</span>
          </span>
          {logos}
        </div>

        <footer className="lib-tile-foot">
          {pick}
          <button
            type="button"
            className="lib-choose-btn"
            aria-label={`Choose download options for ${title}`}
            onClick={choose}
          >
            <Icon name="down" />
            <span>Choose</span>
          </button>
        </footer>
      </article>
    );
  }

  return (
    <div
      ref={observe}
      data-item-key={itemKey}
      className={selected ? 'lib-row selected' : 'lib-row'}
      onContextMenu={openMenu}
    >
      <a className="lib-open lib-row-info" href={href} onClick={open}>
        <span
          className={poster ? 'lib-row-poster' : 'lib-row-poster faux'}
          data-hue={poster ? undefined : posterHue(itemKey)}
          aria-hidden="true"
        >
          {poster ? (
            <LibraryPoster src={poster} eager={eager} />
          ) : (
            <span>{title.slice(0, 2).toUpperCase()}</span>
          )}
        </span>
        <span className="lib-row-copy">
          <span className="lib-row-title">{title}</span>
          {rowLine ? <small className={kind === 'movies' ? 'lib-row-sub num' : 'lib-row-sub'}>{rowLine}</small> : null}
        </span>
      </a>

      <span className="lib-row-date num">{dateLabel}</span>

      <span className="lib-row-qual">
        <span className={`lib-status-pill ${tone}`}>{rowStatus}</span>
      </span>

      <span className="lib-row-logos">{logos ?? <small className="lib-muted">—</small>}</span>

      <div className="lib-row-actions">
        {pick}
        <button
          type="button"
          className="lib-row-dl"
          aria-label={`Download options for ${title}`}
          title={`Download options for ${title}`}
          onClick={choose}
        >
          <Icon name="down" />
        </button>
      </div>
    </div>
  );
});
