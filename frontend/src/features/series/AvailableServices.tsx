import { type ReactNode, type Ref, useCallback, useEffect, useRef, useState } from 'react';
import { useAppRuntime, useAppState } from '../../app/index';
import { ServiceLogo, buildSignInHref, formatOfferTracks, qualityName } from '../../ui/AvailabilityParts';
import { Button, Card } from '../../ui/journeys/Board';
import {
  ConfirmDialog,
  Icon,
  compareDisplayServices,
  displayServiceName,
  displayServiceTag,
  say,
} from '../../ui/index';
import { SeriesMatchPanel } from './SeriesMatchPanel';
import { listingIdentity, listingLabel, listingRowKey, savedListings, sameListing } from './listingEdits';
import { useSaveSeriesConfigMutation } from './queries';
import { held, isManaged, numbering, orderName, seasonRange } from './seriesHelpers';
import type { AppStateData, AvailabilityServiceRow, SeriesConfigEntry, SeriesItem } from './types';
import type { QualityTrackerHandle } from './useQualityTracker';

export function seasonLines(row: AvailabilityServiceRow, listings: AvailabilityServiceRow[] = []) {
  const aliases = row.listing_id ? listings.filter((item) => item.alias_of === row.listing_id) : [];
  const lines: { seasons: number[]; label: string; verified: Record<string, string> }[] = [];
  for (const [key, season] of Object.entries(row.seasons ?? {})) {
    const n = Number(key);
    if (!season || !Number.isInteger(n) || n < 1) continue;
    const verified: Record<string, string> = {};
    const videos = new Set<string>();
    const audioFormats = new Set<string>();
    for (const source of [row, ...aliases.toReversed()]) {
      const info = source.seasons?.[key];
      for (const [code, video] of Object.entries(info?.verified ?? {})) {
        if (code in verified) continue;
        const tracks = info?.verified_tracks?.[code];
        const saved = tracks && formatOfferTracks(tracks);
        const audio = saved?.qualified ?? qualityName(info?.verified_audio?.[code]);
        if (audio) audioFormats.add(saved ? saved.formats.toSorted().join(' · ') : audio);
        videos.add(video);
        verified[code] = [qualityName(video), audio].filter(Boolean).join(' · ');
      }
    }
    const mixed = videos.size > 1 || audioFormats.size > 1;
    const sample = qualityName([season.quality?.video, season.quality?.audio].filter(Boolean).join(' · '));
    const label = mixed
      ? 'Mixed Quality'
      : season.quality_stale
        ? 'Check incomplete'
        : sample
          ? sample + ' (estimate)'
          : 'Quality unknown';
    const last = lines.at(-1);
    if (sample && !mixed && !season.quality_stale && last?.label === label && last.seasons.at(-1) === n - 1) {
      last.seasons.push(n);
      Object.assign(last.verified, verified);
    } else {
      lines.push({ seasons: [n], label, verified });
    }
  }
  return lines;
}

export const states: Record<string, string> = {
  needs_confirmation: 'Needs Confirmation',
  excluded: 'Excluded',
  check_incomplete: 'Check incomplete',
  denied: 'Access denied',
  payment_required: 'Payment required',
  unavailable: 'Unavailable',
};

interface Props {
  state: AppStateData;
  config: SeriesConfigEntry | undefined;
  series: SeriesItem;
  tracker: QualityTrackerHandle;
  actionsRef?: Ref<HTMLDialogElement>;
  actions?: ReactNode;
  focusServices: boolean;
  onSaved: () => void;
  onSavedForRecheck: (tvdbId: number) => void;
}

export function AvailableServices({
  state,
  series,
  config,
  tracker,
  actionsRef,
  actions,
  focusServices,
  onSaved,
  onSavedForRecheck,
}: Props) {
  const runtime = useAppRuntime();
  const { svc } = useAppState();
  const saveMutation = useSaveSeriesConfigMutation(runtime);
  const saving = saveMutation.isPending;
  const error = saveMutation.isError
    ? saveMutation.error instanceof Error
      ? saveMutation.error.message
      : 'Could not save this change'
    : '';
  const heading = useRef<HTMLHeadingElement>(null);
  const [confirm, setConfirm] = useState<'stop' | 'numbering' | null>(null);
  const [editing, setEditing] = useState<AvailabilityServiceRow | null>(null);
  const closeEditor = useCallback(() => {
    setEditing(null);
  }, []);
  const managed = isManaged(config);
  const isHeld = held(state, series, config);
  const order = orderName(series, series.order);
  const saved = savedListings(config);
  const { availability, availabilityError } = tracker;
  const listings = (availability?.services ?? []).filter(
    (row) => row.status !== 'not_found' && row.status !== 'empty',
  );
  // A refresh failure must not make saved corrections impossible to inspect or remove.
  for (const item of saved) {
    if (!listings.some((row) => sameListing(item, row))) {
      const catalog = item.service_options?.['--catalog'];
      listings.push({
        service: item.service,
        url: item.title,
        configured: true,
        status: 'saved',
        ...(typeof catalog === 'string' ? { catalog } : {}),
      });
    }
  }

  // Check saved links before hiding aliases so the fallback cannot add them back.
  const rows = listings.filter((row) => !row.alias_of);

  useEffect(() => {
    if (!focusServices) return;
    const frame = requestAnimationFrame(() => {
      const draft = runtime.drafts.getSetupDraft(series.tvdbId);
      if (draft) {
        setEditing((open) =>
          open ?? {
            service: draft.service,
            status: 'draft',
            ...(draft.catalog ? { catalog: draft.catalog } : {}),
            ...(draft.url ? { url: draft.url } : {}),
            ...(draft.saved_catalog ? { saved_catalog: draft.saved_catalog } : {}),
          },
        );
        return;
      }
      heading.current?.focus({ preventScroll: true });
      heading.current?.scrollIntoView({ block: 'start' });
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [focusServices, runtime.drafts, series.tvdbId]);

  const checked = availability?.services.length || (!availability?.cached && availability?.checked);
  const priority = availability?.priority ?? [];
  const groups = new Map<
    string,
    { adapter: string; displayTag: string; rows: AvailabilityServiceRow[] }
  >();
  for (const row of rows) {
    const displayTag = displayServiceTag(row);
    if (!displayTag) continue;
    const existing = groups.get(displayTag);
    if (existing) {
      existing.rows.push(row);
    } else {
      groups.set(displayTag, { adapter: row.service, displayTag, rows: [row] });
    }
  }
  const services = [...groups.values()].sort((a, b) =>
    compareDisplayServices(
      { service: a.adapter, displayTag: a.displayTag },
      { service: b.adapter, displayTag: b.displayTag },
      priority,
    ),
  );

  async function save(edits: Record<string, unknown>, announcement: string) {
    try {
      await saveMutation.mutateAsync({
        config: state.config,
        tvdbId: series.tvdbId,
        edits,
        onAfterSave: () => {
          say(announcement);
          onSaved();
        },
      });
    } catch {
      // Rendered via saveMutation.error.
    }
  }

  return (
    <section aria-labelledby="available-services" className="series-services">
      <div className="sec">
        <h2 id="available-services" tabIndex={-1} ref={heading}>
          Available Services
        </h2>
        <Button
          variant="ghost"
          disabled={tracker.refreshing}
          onClick={() => { tracker.refresh('?refresh=1'); }}
        >
          <Icon name="retry" /> Refresh
        </Button>
        {!managed && (
          <Button disabled={saving} onClick={() => { void save({ managed: true }, `Managing ${series.title}`); }}>
            Start Managing
          </Button>
        )}
      </div>
      {managed && (
        <dialog
          ref={actionsRef}
          className="series-actions"
          aria-label="Series actions"
          onClick={(event) => {
            const target = event.target;
            if (target === event.currentTarget || (target instanceof Element && target.closest('button'))) {
              event.currentTarget.close();
            }
          }}
        >
          <h2>{series.title}</h2>
          <Card>
            {actions}
            <Button variant="ghost" disabled={saving} onClick={() => { setConfirm('stop'); }}>
              Stop Managing
            </Button>
          </Card>
          <Button variant="secondary">Done</Button>
        </dialog>
      )}
      {isHeld && (
        <div className="match-banner warn" data-match-banner="">
          <div className="match-banner-copy">
            <b>New episodes held</b>
            <small>{`Sonarr changed from ${orderName(series, config?.sonarr_order)} to ${order}.`}</small>
            {saved
              .map((item) => numbering(item, svc))
              .filter(Boolean)
              .map((summary, index) => (
                <small key={index}>{summary}</small>
              ))}
          </div>
          <button
            className="btn sm primary"
            type="button"
            disabled={saving}
            onClick={() => {
              setConfirm('numbering');
            }}
          >
            Check numbering
          </button>
        </div>
      )}
      {confirm && (
        <ConfirmDialog
          open
          danger={confirm === 'stop'}
          title={confirm === 'stop' ? `Stop Managing ${series.title}?` : 'Keep saved numbering?'}
          text={
            confirm === 'stop'
              ? 'Automatic downloads will stop. Saved matches, settings and existing episodes will stay.'
              : `Apply the saved numbering to ${order} on all listings and resume downloads?`
          }
          action={confirm === 'stop' ? 'Stop Managing' : 'Keep and resume'}
          onResolve={(accepted) => {
            setConfirm(null);
            if (!accepted) return;
            if (confirm === 'stop')
              void save({ managed: false }, `Stopped managing ${series.title}`);
            else void save({ sonarr_order: series.order || 'official' }, 'Numbering confirmed');
          }}
        />
      )}
      {managed && editing && config && (
        <SeriesMatchPanel
          row={editing}
          state={state}
          series={series}
          config={config}
          onClose={closeEditor}
          onSavedForRecheck={onSavedForRecheck}
          onConfigUpdated={onSaved}
        />
      )}
      {state.downloader_error && !state.services?.length && (
        <p role="alert" className="fnote bad">
          {state.downloader_error}
        </p>
      )}
      {(error || availabilityError) && (
        <p className="fnote bad" role="alert">
          {error || availabilityError?.message}
          {availabilityError && (
            <button
              className="btn sm"
              type="button"
              onClick={() => {
                tracker.refresh(availabilityError.retryQuery);
              }}
            >
              Try Again
            </button>
          )}
        </p>
      )}
      {!tracker.refreshing && !availabilityError && (!checked || !services.length) && (
        <p>{checked ? 'No matching services found' : 'Not Checked Yet'}</p>
      )}
      <Card className="service-list">
        {services.map(({ adapter: adapterTag, displayTag, rows: serviceRows }) => {
          const serviceName = displayServiceName(displayTag, svc);
          return (
            <section key={displayTag} className="series-service" aria-label={serviceName}>
              <ServiceLogo tag={displayTag} resolveServiceName={svc} decorative />
              <div className="series-service-head">
                <h3>{serviceName}</h3>
                <Button
                  variant="ghost"
                  title={'Refresh ' + serviceName}
                  disabled={tracker.refreshing}
                  aria-label={'Refresh ' + serviceName}
                  onClick={() => {
                    tracker.refresh('?refresh=1&service=' + encodeURIComponent(adapterTag));
                  }}
                >
                  <Icon name="retry" />
                </Button>
              </div>
              {serviceRows.map((row, rowIndex) => {
                const item = saved.find((s) => sameListing(s, row));
                const label = listingLabel(row);
                const summary = item && numbering(item, svc);
                const occurrence = serviceRows
                  .slice(0, rowIndex)
                  .filter((candidate) => listingRowKey(candidate) === listingRowKey(row)).length;
                const identity = listingIdentity(row, saved, occurrence);
                const rowKey = listingRowKey(row, identity);
                const statesSeen = new Set(
                  Object.values(row.seasons ?? {}).flatMap((s) => Object.values(s?.access ?? {})),
                );
                if (row.eligibility === 'eligible') statesSeen.delete('needs_confirmation');
                return (
                  <div className="series-listing" key={rowKey}>
                    {label && <strong>{label}</strong>}
                    {row.url && (row.status === 'saved' || serviceRows.length > 1) && (
                      <small>{displayTag === 'ITUNES' && row.title ? row.title : row.url}</small>
                    )}
                    {states[row.eligibility ?? ''] && <p>{states[row.eligibility ?? '']}</p>}
                    {row.error && <p className="fnote bad">{row.error}</p>}
                    {row.status === 'needs_auth' && (
                      <a
                        className="btn sm"
                        href={buildSignInHref(adapterTag, '#/series/' + String(series.tvdbId))}
                      >
                        Sign in
                      </a>
                    )}
                    {seasonLines(row, listings).map((line) => {
                      const text = seasonRange(line.seasons) + ' · ' + line.label;
                      return Object.keys(line.verified).length ? (
                        <details key={text}>
                          <summary>{text}</summary>
                          {Object.entries(line.verified)
                            .sort()
                            .map(([code, quality]) => (
                              <div key={code}>
                                {code} · {quality}
                              </div>
                            ))}
                        </details>
                      ) : (
                        <div key={text}>{text}</div>
                      );
                    })}
                    {[...statesSeen]
                      .filter((s) => s !== row.eligibility && states[s])
                      .map((s) => (
                        <small key={s}>{states[s]}</small>
                      ))}
                    {summary && !isHeld && <small>Saved numbering · {summary}</small>}
                    {managed && (
                      <Button
                        variant="ghost"
                        disabled={saving}
                        aria-description={[serviceName, label, row.url].filter(Boolean).join(' · ')}
                        onClick={() => {
                          setEditing(row);
                        }}
                      >
                        {item ? <>Edit match<span className="sr"> and numbering</span></> : 'Confirm or correct match'}
                      </Button>
                    )}
                  </div>
                );
              })}
            </section>
          );
        })}
      </Card>
      {tracker.refreshing && <p role="status">Checking configured services</p>}
    </section>
  );
}
