'use client';

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { apiRequest } from './api';
import { Icon } from './icons';
import { LoginForm } from './login-form';
import { homeHref } from './navigation';
import { Badge, EmptyState, StatCard } from './ui';

const STEPS = [
  {
    id: 'connexion',
    title: 'Connexion',
    icon: 'shield',
    description: 'Authentification réelle et contrôle du rôle avant toute action.',
  },
  {
    id: 'machines',
    title: 'Machines',
    icon: 'server',
    description: 'Parc matériel lu en base, avec la machine de démonstration isolée.',
  },
  {
    id: 'seance',
    title: 'Séance',
    icon: 'calendar',
    description: 'Patient et séance explicitement marqués comme données simulées.',
  },
  {
    id: 'surveillance',
    title: 'Surveillance',
    icon: 'monitor-heart',
    description: 'Dernière mesure, alertes et fraîcheur des données, sans chiffre inventé.',
  },
  {
    id: 'normale',
    title: 'Télémétrie normale',
    icon: 'activity',
    description: 'Un payload fixe traverse MQTT, validation, persistance et seuils.',
  },
  {
    id: 'critique',
    title: 'Alerte critique',
    icon: 'alert-triangle',
    description: 'Une PA à 240 mmHg doit produire une alerte critique réelle.',
  },
  {
    id: 'ocr',
    title: 'OCR image',
    icon: 'image',
    description: 'JPEG synthétique ou fichier local, publié vers le pipeline OCR.',
  },
  {
    id: 'historique',
    title: 'Historique',
    icon: 'history',
    description: 'Mesures, alertes et événements techniques réellement persistés.',
  },
  {
    id: 'dashboard',
    title: 'Tableau de bord',
    icon: 'layout-dashboard',
    description: 'Indicateurs et série PA calculés à partir de la base.',
  },
  {
    id: 'securite',
    title: 'Sécurité & limites',
    icon: 'lock',
    description: 'Sondes d’accès anonyme, droits du rôle et limites explicites.',
  },
];

const METRICS = [
  { key: 'PA', label: 'Pression artérielle', unit: 'mmHg', icon: 'activity' },
  { key: 'PV', label: 'Pression veineuse', unit: 'mmHg', icon: 'activity' },
  { key: 'PTM', label: 'Pression transmembranaire', unit: 'mmHg', icon: 'activity' },
  { key: 'Qb', label: 'Débit sanguin', unit: 'mL/min', icon: 'waves' },
  { key: 'UF_rate', label: 'Taux UF', unit: 'mL/h', icon: 'gauge' },
  { key: 'UF', label: 'Volume UF', unit: 'mL', icon: 'database' },
  { key: 'Heparin', label: 'Héparine', unit: 'UI/h', icon: 'stethoscope' },
];

const CLINICAL_ROLES = new Set(['admin', 'docteur', 'infirmier']);
const CRITICAL_LEVELS = new Set(['HIGH', 'RED', 'CRITIQUE', 'CRITICAL', 'SEVERE']);

function roleSlug(user) {
  return String(user?.role || '').trim().toLowerCase();
}

function fmt(value, digits = 1) {
  if (value === null || value === undefined || value === '') return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return number.toLocaleString('fr-FR', {
    maximumFractionDigits: digits,
    minimumFractionDigits: Number.isInteger(number) ? 0 : digits,
  });
}

function formatDateTime(value) {
  if (!value) return 'Date inconnue';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Date inconnue';
  return date.toLocaleString('fr-FR');
}

function formatTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
}

function ageLabel(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return `il y a ${seconds} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `il y a ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `il y a ${hours} h`;
  return formatDateTime(value);
}

function severityTone(severity) {
  if (severity === 'critical') return 'crit';
  if (severity === 'warning') return 'warn';
  return 'ok';
}

function severityLabel(severity) {
  if (severity === 'critical') return 'Critique';
  if (severity === 'warning') return 'Vigilance';
  return 'Information';
}

function measurementStatus(measurement) {
  if (!measurement) return { label: 'Aucune mesure', tone: 'neutral' };
  const status = measurement.status;
  if (status === 'critical') return { label: 'Critique', tone: 'crit' };
  if (status === 'warning') return { label: 'Vigilance', tone: 'warn' };
  if (status === 'failed') return { label: 'Extraction en échec', tone: 'crit' };
  if (status === 'rejected') return { label: 'Mesure rejetée', tone: 'warn' };
  if (status === 'stable') return { label: 'Stable', tone: 'ok' };
  return { label: 'Indéterminé', tone: 'neutral' };
}

function criticalAlerts(alerts = []) {
  return alerts.filter((alert) => CRITICAL_LEVELS.has(String(alert.level || alert.niveau || '').toUpperCase()) || alert.severity === 'critical');
}

function openCriticalAlerts(alerts = [], sessionId = null) {
  return criticalAlerts(alerts).filter((alert) => {
    const status = String(alert.status || '').toUpperCase();
    const sameSession = !sessionId || String(alert.session_id || '') === String(sessionId);
    return ['NEW', 'ACK', 'IN_PROGRESS'].includes(status) && sameSession;
  });
}

function stepDone(stepId, { profile, overview, runs, security }) {
  if (stepId === 'connexion') return Boolean(profile);
  if (stepId === 'machines') return Boolean(overview?.environment?.ready && overview?.machines?.some((m) => m.is_demo));
  if (stepId === 'seance') return Boolean(overview?.session?.id);
  if (stepId === 'surveillance') return Boolean(overview?.latest_measurement);
  if (stepId === 'normale') return runs.normal?.status === 'completed';
  if (stepId === 'critique') {
    if (runs.critical?.status !== 'completed') return false;
    return (
      criticalAlerts(runs.critical.alerts).length > 0
      || openCriticalAlerts(overview?.alerts, overview?.session?.id).length > 0
    );
  }
  if (stepId === 'ocr') return runs.image?.status === 'completed';
  if (stepId === 'historique') return Boolean(overview?.measurements?.length || overview?.alerts?.length);
  if (stepId === 'dashboard') return Boolean(overview?.dashboard);
  if (stepId === 'securite') return Boolean(security.checks.length && security.checks.every((check) => check.pass));
  return false;
}

function Logo() {
  return (
    <Link href="/" className="flex items-center gap-2.5">
      <span className="grid h-9 w-9 place-items-center rounded-xl bg-brand-700 text-white shadow-sm">
        <Icon name="activity" className="h-5 w-5" />
      </span>
      <span className="leading-tight">
        <span className="block font-serif text-[17px] font-semibold tracking-tight text-body">
          PFA-Dialyse
        </span>
        <span className="block text-[11px] text-body-faint">Démonstration guidée</span>
      </span>
    </Link>
  );
}

function DemoBadge() {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-warning/30 bg-warning-soft px-2.5 py-1 text-[11px] font-medium text-warning">
      <span className="h-1.5 w-1.5 rounded-full bg-warning" />
      Environnement de démonstration
    </span>
  );
}

function PageShell({ children, headerActions = null }) {
  return (
    <div className="min-h-screen bg-canvas text-body">
      <header className="sticky top-0 z-40 border-b border-line bg-surface/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-3 px-4 py-3 sm:px-6">
          <Logo />
          <DemoBadge />
          <div className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-2">
            <Link
              href="/"
              className="hidden rounded-lg px-3 py-2 text-sm text-body-soft hover:bg-surface-sunken hover:text-body sm:inline-flex"
            >
              Accueil
            </Link>
            {headerActions}
          </div>
        </div>
      </header>
      {children}
    </div>
  );
}

function Notice({ notice, onClose }) {
  if (!notice) return null;
  const tones = {
    success: 'border-stable/30 bg-stable-soft text-body',
    warning: 'border-warning/30 bg-warning-soft text-body',
    error: 'border-critical/30 bg-critical-soft text-body',
    info: 'border-line bg-surface-sunken text-body',
  };
  const icons = {
    success: 'check-circle',
    warning: 'alert-triangle',
    error: 'alert-circle',
    info: 'sparkles',
  };
  return (
    <div
      role="status"
      className={`mb-5 flex items-start gap-3 rounded-card border p-4 text-sm ${tones[notice.tone] || tones.info}`}
    >
      <Icon name={icons[notice.tone] || 'alert-circle'} className="mt-0.5 h-4 w-4 shrink-0" />
      <p className="min-w-0 flex-1 leading-relaxed">{notice.message}</p>
      <button
        type="button"
        onClick={onClose}
        className="rounded p-0.5 text-body-faint hover:text-body"
        aria-label="Fermer le message"
      >
        ×
      </button>
    </div>
  );
}

function StepRail({ current, onSelect, done }) {
  return (
    <aside className="min-w-0 max-w-full rounded-card border border-line bg-surface p-3 lg:sticky lg:top-24 lg:self-start">
      <div className="mb-3 flex items-center justify-between px-2">
        <p className="text-xs font-medium uppercase tracking-wide text-body-faint">Parcours</p>
        <span className="text-xs text-body-faint">
          {done.filter(Boolean).length}/{STEPS.length}
        </span>
      </div>
      <div className="flex gap-2 overflow-x-auto pb-1 lg:block lg:space-y-1 lg:overflow-visible">
        {STEPS.map((step, index) => {
          const active = index === current;
          return (
            <button
              key={step.id}
              type="button"
              onClick={() => onSelect(index)}
              aria-current={active ? 'step' : undefined}
              className={`flex min-w-[9.5rem] items-start gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors lg:min-w-0 lg:w-full ${
                active
                  ? 'bg-brand-50 text-brand-900 dark:bg-brand-950 dark:text-brand-100'
                  : 'text-body-soft hover:bg-surface-sunken hover:text-body'
              }`}
            >
              <span
                className={`mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full text-[11px] font-semibold ${
                  done[index]
                    ? 'bg-stable text-white'
                    : active
                      ? 'bg-brand-700 text-white'
                      : 'bg-surface-sunken text-body-faint'
                }`}
              >
                {done[index] ? <Icon name="check" className="h-3.5 w-3.5" /> : index + 1}
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-medium leading-snug">{step.title}</span>
                <span className="mt-0.5 hidden text-xs leading-snug text-body-faint lg:block">
                  {step.description}
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </aside>
  );
}

function MetricGrid({ measurement, columns = 'sm:grid-cols-2 xl:grid-cols-4' }) {
  const metrics = measurement?.metrics || {};
  return (
    <div className={`grid gap-3 ${columns}`}>
      {METRICS.map((metric) => (
        <div key={metric.key} className="rounded-xl border border-line bg-surface p-3.5">
          <div className="flex items-center gap-2 text-xs text-body-faint">
            <Icon name={metric.icon} className="h-3.5 w-3.5" />
            <span>{metric.label}</span>
          </div>
          <p className="mt-2 flex items-baseline gap-1.5">
            <span className="text-xl font-semibold tabular-nums text-body">{fmt(metrics[metric.key])}</span>
            <span className="text-[11px] text-body-faint">{metric.unit}</span>
          </p>
        </div>
      ))}
    </div>
  );
}

function AlertsList({ alerts = [], empty = 'Aucune alerte pour cette mesure.' }) {
  if (!alerts.length) {
    return (
      <div className="flex items-start gap-2.5 rounded-xl border border-line bg-surface-sunken p-3.5 text-sm text-body-soft">
        <Icon name="check-circle" className="mt-0.5 h-4 w-4 shrink-0 text-stable" />
        <span>{empty}</span>
      </div>
    );
  }
  return (
    <div className="space-y-2.5">
      {alerts.map((alert) => (
        <div
          key={alert.id}
          className={`rounded-xl border p-3.5 ${
            alert.severity === 'critical'
              ? 'border-critical/30 bg-critical-soft'
              : alert.severity === 'warning'
                ? 'border-warning/30 bg-warning-soft'
                : 'border-line bg-surface-sunken'
          }`}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Badge label={severityLabel(alert.severity)} tone={severityTone(alert.severity)} dot />
            <span className="text-xs text-body-faint">{alert.parameter_label || alert.parameter || 'Alerte'}</span>
            {alert.reference && (
              <span className="rounded-md bg-surface/80 px-2 py-1 text-[11px] text-body-soft">
                Seuil {alert.reference}
              </span>
            )}
          </div>
          <p className="mt-2 text-sm leading-relaxed text-body">{alert.message}</p>
          <p className="mt-1.5 text-xs text-body-faint">
            Valeur mesurée : {fmt(alert.measured_value)} {alert.unit || ''} · {formatDateTime(alert.timestamp)} · statut {alert.status}
          </p>
        </div>
      ))}
    </div>
  );
}

function RunResult({ run, empty, meta = null, columns = 'sm:grid-cols-2 xl:grid-cols-4' }) {
  if (!run) {
    return (
      <div className="rounded-xl border border-dashed border-line bg-surface-sunken p-4 text-sm text-body-soft">
        {empty}
      </div>
    );
  }
  const status = run.status;
  if (['sending', 'queued', 'processing', 'pending'].includes(status)) {
    return (
      <div className="rounded-xl border border-brand-200 bg-brand-50 p-4 text-sm text-brand-900 dark:border-brand-900 dark:bg-brand-950 dark:text-brand-100">
        <p className="flex items-center gap-2 font-medium">
          <Icon name="refresh" className="h-4 w-4 animate-spin" />
          {status === 'sending' ? 'Envoi au pipeline…' : 'Traitement MQTT / IA en cours…'}
        </p>
        {run.runId && <p className="mt-2 break-all text-xs opacity-80">Run : {run.runId}</p>}
        {run.events?.length > 0 && (
          <p className="mt-2 text-xs opacity-80">
            {run.events.length} événement(s) technique(s) reçu(s). La mesure n’est affichée qu’après persistance.
          </p>
        )}
      </div>
    );
  }
  if (status === 'error' || status === 'failed') {
    return (
      <div className="rounded-xl border border-critical/30 bg-critical-soft p-4 text-sm text-body">
        <p className="flex items-center gap-2 font-medium text-critical">
          <Icon name="alert-circle" className="h-4 w-4" />
          Le scénario n’a pas abouti.
        </p>
        <p className="mt-1.5 leading-relaxed">{run.error || 'Le pipeline a signalé une erreur.'}</p>
        {run.runId && <p className="mt-2 break-all text-xs text-body-faint">Run : {run.runId}</p>}
      </div>
    );
  }
  if (status === 'completed') {
    return (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2 text-xs text-body-faint">
          <Badge label="Mesure relue en base" tone="ok" dot />
          <span>Source : {run.measurement?.source || '—'}</span>
          <span>Validation : {run.measurement?.status_validation || '—'}</span>
          <span>Run : {run.runId}</span>
        </div>
        {meta}
        <MetricGrid measurement={run.measurement} columns={columns} />
        <div>
          <p className="mb-2 text-xs font-medium uppercase tracking-wide text-body-faint">Alertes rattachées à cette mesure</p>
          <AlertsList alerts={run.alerts || []} empty="Aucune alerte pour cette mesure." />
        </div>
      </div>
    );
  }
  return null;
}

function TrendChart({ series = [] }) {
  const points = series.filter((point) => Number.isFinite(Number(point.PA)));
  if (points.length < 2) {
    return (
      <EmptyState
        title="Pas encore assez de mesures pour tracer une tendance"
        body="La courbe apparaîtra dès que plusieurs mesures de démonstration seront persistées. Aucune valeur de remplissage n’est ajoutée."
        icon="activity"
      />
    );
  }
  const width = 720;
  const height = 190;
  const padX = 38;
  const padY = 22;
  const values = points.map((point) => Number(point.PA));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(1, max - min);
  const x = (index) => padX + (index / (points.length - 1)) * (width - padX * 2);
  const y = (value) => height - padY - ((value - min) / span) * (height - padY * 2);
  const path = points.map((point, index) => `${index === 0 ? 'M' : 'L'} ${x(index)} ${y(Number(point.PA))}`).join(' ');

  return (
    <div className="rounded-xl border border-line bg-surface p-3">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`Évolution réelle de la pression artérielle sur ${points.length} mesures`}
        className="h-auto w-full text-brand-600 dark:text-brand-300"
      >
        <line x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} stroke="currentColor" strokeOpacity="0.15" />
        <line x1={padX} y1={padY} x2={padX} y2={height - padY} stroke="currentColor" strokeOpacity="0.15" />
        <path d={path} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" />
        {points.map((point, index) => (
          <circle key={`${point.timestamp}-${index}`} cx={x(index)} cy={y(Number(point.PA))} r="3" fill="currentColor" />
        ))}
        <text x={padX} y={14} fill="currentColor" fontSize="11" opacity="0.7">
          PA max {fmt(max)} mmHg
        </text>
        <text x={padX} y={height - 5} fill="currentColor" fontSize="11" opacity="0.7">
          PA min {fmt(min)} mmHg
        </text>
      </svg>
      <p className="px-2 pb-1 text-xs text-body-faint">
        {formatTime(points[0]?.timestamp)} → {formatTime(points[points.length - 1]?.timestamp)} · valeurs lues dans la base de démonstration.
      </p>
    </div>
  );
}

function LoginGate({ onSuccess }) {
  return (
    <PageShell>
      <div className="mx-auto grid max-w-6xl gap-8 px-4 py-10 sm:px-6 lg:grid-cols-[1.05fr_0.95fr] lg:items-center lg:py-16">
        <section>
          <p className="inline-flex items-center gap-2 rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-xs font-medium text-brand-800 dark:border-brand-900 dark:bg-brand-950 dark:text-brand-200">
            <Icon name="play" className="h-3.5 w-3.5" />
            Parcours de démonstration en 10 étapes
          </p>
          <h1 className="mt-5 font-serif text-4xl leading-tight tracking-tight text-body sm:text-5xl">
            Vérifier le pipeline, pas seulement l’écran.
          </h1>
          <p className="mt-4 max-w-xl text-base leading-relaxed text-body-soft">
            Chaque bouton déclenche une action réelle : publication MQTT contrôlée par
            le serveur, traitement du listener, OCR, validation, persistance et
            alertes. Les valeurs affichées sont celles relues en base.
          </p>

          <ul className="mt-7 space-y-3 text-sm text-body-soft">
            {[
              ['shield', 'Connexion et rôles', 'Aucun mot de passe n’est prérempli ni exposé côté navigateur.'],
              ['database', 'Données isolées', 'Machine, patient et séance dédiés, marqués « démonstration ».'],
              ['image', 'OCR sans caméra', 'JPEG synthétique ou fichier local, publié vers le pipeline.'],
              ['alert-triangle', 'Seuils déterministes', 'L’IA ne décide jamais d’une conduite clinique.'],
            ].map(([icon, title, body]) => (
              <li key={title} className="flex items-start gap-3">
                <span className="mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-surface-sunken text-brand-700 dark:text-brand-300">
                  <Icon name={icon} className="h-4 w-4" />
                </span>
                <span>
                  <span className="block font-medium text-body">{title}</span>
                  <span className="mt-0.5 block text-body-soft">{body}</span>
                </span>
              </li>
            ))}
          </ul>

          <p className="mt-7 rounded-xl border border-warning/30 bg-warning-soft p-3.5 text-xs leading-relaxed text-body-soft">
            En mode démonstration, l’environnement ne remplace pas une validation
            clinique. n8n n’est pas déployé, Gemini peut être instable et aucune
            caméra ou Raspberry Pi réelle n’est connectée.
          </p>
        </section>

        <LoginForm embedded onSuccess={onSuccess} />
      </div>
    </PageShell>
  );
}

function AuthMessage({ title, body, children }) {
  return (
    <PageShell>
      <main className="mx-auto max-w-2xl px-4 py-16 sm:px-6">
        <div className="rounded-card border border-line bg-surface p-6 sm:p-8">
          <span className="grid h-11 w-11 place-items-center rounded-xl bg-warning-soft text-warning">
            <Icon name="shield" className="h-5 w-5" />
          </span>
          <h1 className="mt-4 font-serif text-2xl tracking-tight text-body">{title}</h1>
          <p className="mt-2 text-sm leading-relaxed text-body-soft">{body}</p>
          <div className="mt-6 flex flex-wrap gap-2">{children}</div>
        </div>
      </main>
    </PageShell>
  );
}

function SecurityPanel({ profile, security, onRun }) {
  const role = roleSlug(profile);
  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs text-body-faint">Compte connecté</p>
          <p className="mt-1 text-lg font-semibold text-body">{profile.username}</p>
          <p className="mt-1 text-sm text-body-soft">Rôle : {profile.role || '—'}</p>
        </div>
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs text-body-faint">Périmètre</p>
          <p className="mt-1 text-sm leading-relaxed text-body-soft">
            Les scénarios de démonstration sont refusés au technicien et à tout
            visiteur anonyme. Les endpoints recoupent la session Django réelle.
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onRun}
          disabled={security.running}
          className="inline-flex items-center gap-2 rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-60"
        >
          <Icon name={security.running ? 'refresh' : 'shield'} className={`h-4 w-4 ${security.running ? 'animate-spin' : ''}`} />
          {security.running ? 'Sondes en cours…' : 'Exécuter les sondes d’accès'}
        </button>
        <span className="text-xs text-body-faint">
          Role attendu pour /api/monitoring/ : {role === 'admin' ? '200' : '403'}
        </span>
      </div>

      {security.checks.length > 0 && (
        <div className="overflow-hidden rounded-xl border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-surface-sunken text-xs text-body-faint">
              <tr>
                <th className="px-3 py-2.5 font-medium">Sonde</th>
                <th className="px-3 py-2.5 font-medium">Attendu</th>
                <th className="px-3 py-2.5 font-medium">Réel</th>
                <th className="px-3 py-2.5 font-medium">Résultat</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {security.checks.map((check) => (
                <tr key={check.id}>
                  <td className="px-3 py-3 text-body">{check.label}</td>
                  <td className="px-3 py-3 tabular-nums text-body-soft">{check.expected}</td>
                  <td className="px-3 py-3 tabular-nums text-body">{check.actual}</td>
                  <td className="px-3 py-3">
                    <Badge label={check.pass ? 'PASS' : 'FAIL'} tone={check.pass ? 'ok' : 'crit'} dot />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="rounded-xl border border-warning/30 bg-warning-soft p-4 text-sm leading-relaxed text-body-soft">
        <p className="font-medium text-body">Limites assumées</p>
        <ul className="mt-2 list-disc space-y-1.5 pl-5">
          <li>Pas de caméra ni de Raspberry Pi réelle : OCR sur JPEG synthétiques et fichiers locaux.</li>
          <li>n8n n’est pas déployé ; le webhook de notification critique peut être indisponible sans bloquer la mesure.</li>
          <li>Gemini peut être instable ; Ollama sert de repli et un échec d’extraction est affiché sans valeur inventée.</li>
          <li>Les seuils cliniques ne sont pas modifiés par la démonstration et l’IA ne décide pas d’une conduite.</li>
          <li>Les données de démonstration sont isolées sur DEMO-01 et marquées ; aucun patient réel n’est utilisé.</li>
        </ul>
      </div>
    </div>
  );
}

function DemoWorkspace({ profile, onLogout, onSessionExpired }) {
  const [step, setStep] = useState(0);
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [notice, setNotice] = useState(null);
  const [setupBusy, setSetupBusy] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [runs, setRuns] = useState({ normal: null, critical: null, image: null });
  const [imagePreview, setImagePreview] = useState('');
  const [security, setSecurity] = useState({ running: false, checks: [] });
  const previewRef = useRef('');

  const refresh = useCallback(async ({ silent = false } = {}) => {
    if (!silent) setLoading(true);
    try {
      const payload = await apiRequest('/api/demo/overview/');
      setOverview(payload.data || null);
      setLoadError('');
      return payload.data || null;
    } catch (error) {
      if (error.status === 401) {
        onSessionExpired();
        return null;
      }
      setLoadError(error.message || 'Lecture de la démonstration impossible.');
      return null;
    } finally {
      if (!silent) setLoading(false);
    }
  }, [onSessionExpired]);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(() => refresh({ silent: true }), 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => () => {
    if (previewRef.current.startsWith('blob:')) URL.revokeObjectURL(previewRef.current);
  }, []);

  function setPreview(url) {
    if (previewRef.current.startsWith('blob:')) URL.revokeObjectURL(previewRef.current);
    previewRef.current = url;
    setImagePreview(url);
  }

  function updateRun(kind, patch) {
    setRuns((previous) => ({
      ...previous,
      [kind]: { ...(previous[kind] || {}), ...patch },
    }));
  }

  async function postForm(path, formData) {
    const response = await fetch(path, {
      method: 'POST',
      body: formData,
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch {
      payload = {};
    }
    if (!response.ok || payload.success === false) {
      const error = new Error(payload.error || `Requête échouée (${response.status})`);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  async function waitForRun(kind, runId) {
    const deadline = Date.now() + (kind === 'image' ? 120000 : 30000);
    while (Date.now() < deadline) {
      await new Promise((resolve) => window.setTimeout(resolve, kind === 'image' ? 2500 : 1000));
      const payload = await apiRequest(`/api/demo/runs/${encodeURIComponent(runId)}/`);
      const data = payload.data;
      updateRun(kind, { status: data.status, events: data.events || [] });
      if (data.status === 'completed') return data;
      if (data.status === 'failed') {
        const failure = (data.events || []).find((event) => event.severity === 'ERROR');
        throw new Error(failure?.message || 'Le pipeline a signalé un échec.');
      }
    }
    throw new Error(
      kind === 'image'
        ? 'Aucune mesure OCR n’est revenue dans le délai. Vérifiez le service IA et le listener, puis relancez.'
        : 'Aucune mesure n’est revenue dans le délai. Vérifiez le broker et le listener, puis relancez.',
    );
  }

  async function prepareDemo() {
    setSetupBusy(true);
    setNotice(null);
    try {
      await apiRequest('/api/demo/environment/', { method: 'POST' });
      await refresh();
      setNotice({ tone: 'success', message: 'Environnement de démonstration prêt. Machine, patient et séance sont isolés et marqués.' });
      setStep(2);
    } catch (error) {
      setNotice({ tone: 'error', message: error.message || 'Préparation impossible.' });
    } finally {
      setSetupBusy(false);
    }
  }

  async function runScenario(kind) {
    if (busyAction) return;
    setBusyAction(kind);
    setNotice(null);
    updateRun(kind, { status: 'sending', error: '', runId: '', measurement: null, alerts: [], events: [] });
    try {
      const payload = await apiRequest('/api/demo/telemetry/', {
        method: 'POST',
        body: JSON.stringify({ scenario: kind }),
      });
      const data = payload.data;
      updateRun(kind, { status: 'queued', runId: data.run_id, note: data.note });
      const result = await waitForRun(kind, data.run_id);
      const alerts = result.alerts || [];
      updateRun(kind, {
        status: 'completed',
        runId: data.run_id,
        measurement: result.measurement,
        alerts,
        completedAt: new Date().toISOString(),
      });
      const refreshed = await refresh({ silent: true });
      const newlyCritical = criticalAlerts(alerts).length > 0;
      const existingCritical = openCriticalAlerts(
        refreshed?.alerts || [],
        refreshed?.session?.id || overview?.session?.id,
      );
      if (kind === 'critical') {
        if (newlyCritical) {
          setNotice({ tone: 'warning', message: 'Mesure critique persistée et alerte réellement créée. Consultez le détail ci-dessous.' });
        } else if (existingCritical.length > 0) {
          setNotice({
            tone: 'info',
            message: 'Mesure critique persistée. Le cooldown de 15 min est actif : l’alerte critique déjà ouverte pour cette séance reste affichée ci-dessous.',
          });
        } else {
          setNotice({
            tone: 'warning',
            message: 'Mesure critique persistée, mais aucune alerte n’a été créée. Vérifiez les seuils de la séance et le statut des alertes.',
          });
        }
      } else {
        setNotice({ tone: 'success', message: 'Mesure normale persistée. Les valeurs affichées sont relues en base.' });
      }
    } catch (error) {
      updateRun(kind, { status: 'error', error: error.message || 'Scénario en échec.' });
      setNotice({ tone: 'error', message: error.message || 'Scénario en échec.' });
    } finally {
      setBusyAction('');
    }
  }

  async function submitImage(file) {
    if (busyAction) return;
    if (file && !['image/jpeg', 'image/png'].includes(file.type)) {
      setNotice({ tone: 'error', message: 'Choisissez un fichier JPEG ou PNG.' });
      return;
    }
    setBusyAction('image');
    setNotice(null);
    updateRun('image', { status: 'sending', error: '', runId: '', measurement: null, alerts: [], events: [] });
    if (file) {
      setPreview(URL.createObjectURL(file));
    } else {
      setPreview('/api/demo/image/synthetic/');
    }
    try {
      let payload;
      if (file) {
        const formData = new FormData();
        formData.append('image', file);
        payload = await postForm('/api/demo/image/', formData);
      } else {
        payload = await apiRequest('/api/demo/image/', {
          method: 'POST',
          body: JSON.stringify({ source: 'synthetic', filename: 'synth_05.jpg' }),
        });
      }
      const data = payload.data;
      updateRun('image', { status: 'queued', runId: data.run_id, note: data.note, image: data.image });
      const result = await waitForRun('image', data.run_id);
      updateRun('image', {
        status: 'completed',
        runId: data.run_id,
        measurement: result.measurement,
        alerts: result.alerts || [],
        completedAt: new Date().toISOString(),
      });
      await refresh({ silent: true });
      setNotice({
        tone: result.measurement?.extraction_status === 'FAILED' ? 'warning' : 'success',
        message:
          result.measurement?.extraction_status === 'FAILED'
            ? 'L’image a été traitée mais l’extraction IA a échoué : aucune valeur n’a été inventée.'
            : 'Image traitée par le pipeline OCR ; les valeurs affichées proviennent de la mesure persistée.',
      });
    } catch (error) {
      updateRun('image', { status: 'error', error: error.message || 'OCR en échec.' });
      setNotice({ tone: 'error', message: error.message || 'OCR en échec.' });
    } finally {
      setBusyAction('');
    }
  }

  function onFileSelected(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (file) submitImage(file);
  }

  const done = useMemo(
    () => STEPS.map((item) => stepDone(item.id, { profile, overview, runs, security })),
    [profile, overview, runs, security],
  );
  const stepMeta = STEPS[step];
  const environmentReady = Boolean(overview?.environment?.ready);
  const session = overview?.session;
  const latest = overview?.latest_measurement;
  const measurements = overview?.measurements || [];
  const alerts = overview?.alerts || [];
  const dashboard = overview?.dashboard;
  const openCritical = openCriticalAlerts(alerts, session?.id);

  async function runSecurityChecks() {
    setSecurity((previous) => ({ ...previous, running: true }));
    const role = roleSlug(profile);
    const checksToRun = [
      { id: 'anon-overview', label: 'Anonyme → /api/demo/overview/', path: '/api/demo/overview/', credentials: 'omit', expected: 401 },
      { id: 'anon-telemetry', label: 'Anonyme → POST /api/demo/telemetry/', path: '/api/demo/telemetry/', credentials: 'omit', method: 'POST', body: JSON.stringify({ scenario: 'normal' }), expected: 401 },
      { id: 'role-overview', label: 'Rôle connecté → /api/demo/overview/', path: '/api/demo/overview/', credentials: 'same-origin', expected: 200 },
      { id: 'role-monitoring', label: 'Rôle connecté → /api/monitoring/', path: '/api/monitoring/', credentials: 'same-origin', expected: role === 'admin' ? 200 : 403 },
    ];
    const results = [];
    for (const check of checksToRun) {
      try {
        const response = await fetch(check.path, {
          method: check.method || 'GET',
          credentials: check.credentials,
          cache: 'no-store',
          headers: {
            Accept: 'application/json',
            ...(check.body ? { 'Content-Type': 'application/json' } : {}),
          },
          body: check.body,
        });
        results.push({ ...check, actual: response.status, pass: response.status === check.expected });
      } catch {
        results.push({ ...check, actual: 'erreur réseau', pass: false });
      }
    }
    setSecurity({ running: false, checks: results });
    const passed = results.filter((check) => check.pass).length;
    setNotice({
      tone: passed === results.length ? 'success' : 'warning',
      message: `${passed}/${results.length} sonde(s) d’accès conforme(s). Les statuts affichés sont les réponses HTTP réelles.`,
    });
  }

  return (
    <PageShell
      headerActions={
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2 text-sm">
          <span className="hidden items-center gap-2 text-body-soft sm:flex">
            <Icon name="user" className="h-4 w-4" />
            {profile.username} · {profile.role}
          </span>
          <Link
            href={homeHref(profile)}
            className="rounded-lg border border-line px-3 py-2 text-sm text-body-soft hover:bg-surface-sunken hover:text-body"
          >
            Plateforme
          </Link>
          <button
            type="button"
            onClick={onLogout}
            className="rounded-lg border border-line px-3 py-2 text-sm text-body-soft hover:bg-surface-sunken hover:text-body"
          >
            Déconnexion
          </button>
        </div>
      }
    >
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:py-8">
        <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="text-xs font-medium uppercase tracking-[0.16em] text-brand-700 dark:text-brand-300">
              Mode démonstration
            </p>
            <h1 className="mt-1.5 font-serif text-2xl tracking-tight text-body sm:text-3xl">
              Parcours interactif — {STEPS.length} étapes
            </h1>
            <p className="mt-1.5 max-w-3xl text-sm leading-relaxed text-body-soft">
              Toutes les actions ci-dessous passent par le backend. Aucun topic MQTT
              arbitraire, aucune mesure forcée et aucun mot de passe n’est codé côté
              navigateur.
            </p>
          </div>
          <div className="flex items-center gap-2 text-xs text-body-faint">
            <span className={`h-2 w-2 rounded-full ${environmentReady ? 'bg-stable' : 'bg-warning'}`} />
            {environmentReady ? `DEMO-01 prête · ${DEMO_MACHINE_LABEL}` : 'Environnement à préparer'}
          </div>
        </div>

        <Notice notice={notice} onClose={() => setNotice(null)} />

        {loadError && (
          <div className="mb-5 rounded-card border border-critical/30 bg-critical-soft p-4 text-sm text-body">
            <p className="font-medium text-critical">Lecture de la démonstration interrompue</p>
            <p className="mt-1">{loadError}</p>
            <button type="button" onClick={() => refresh()} className="mt-3 rounded-lg border border-line px-3 py-2 text-xs hover:bg-surface">
              Réessayer
            </button>
          </div>
        )}

        <div className="mb-5 h-1.5 overflow-hidden rounded-full bg-surface-sunken">
          <div className="h-full rounded-full bg-brand-600 transition-all" style={{ width: `${((step + 1) / STEPS.length) * 100}%` }} />
        </div>

        <div className="grid gap-5 lg:grid-cols-[280px_minmax(0,1fr)]">
          <StepRail current={step} onSelect={setStep} done={done} />

          <section className="min-w-0 rounded-card border border-line bg-surface">
            <div className="border-b border-line p-5 sm:p-6">
              <div className="flex flex-wrap items-start gap-3">
                <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-brand-50 text-brand-800 dark:bg-brand-950 dark:text-brand-200">
                  <Icon name={stepMeta.icon} className="h-5 w-5" />
                </span>
                <div className="min-w-0">
                  <p className="text-xs font-medium uppercase tracking-wide text-body-faint">
                    Étape {step + 1} sur {STEPS.length}
                  </p>
                  <h2 className="mt-0.5 font-serif text-xl tracking-tight text-body sm:text-2xl">{stepMeta.title}</h2>
                  <p className="mt-1 text-sm leading-relaxed text-body-soft">{stepMeta.description}</p>
                </div>
                {done[step] && <span className="ml-auto"><Badge label="Validée" tone="ok" dot /></span>}
              </div>
            </div>

            <div className="p-5 sm:p-6">
              {loading && !overview ? (
                <div className="space-y-3">
                  <div className="h-4 w-1/2 animate-pulse rounded bg-surface-sunken" />
                  <div className="h-24 animate-pulse rounded-xl bg-surface-sunken" />
                  <div className="h-24 animate-pulse rounded-xl bg-surface-sunken" />
                </div>
              ) : (
                <>
                  {step === 0 && (
                    <div className="space-y-5">
                      <div className="grid gap-3 sm:grid-cols-3">
                        <StatCard label="Utilisateur" value={profile.username} hint="Session Django réelle" icon="user" tone="brand" />
                        <StatCard label="Rôle" value={profile.role || '—'} hint="Autorisations vérifiées côté serveur" icon="shield" />
                        <StatCard label="Première connexion" value={profile.first_login ? 'À changer' : 'Non'} hint="Le mot de passe doit être renouvelé si nécessaire" icon="lock" />
                      </div>
                      <div className="rounded-xl border border-line bg-surface-sunken p-4 text-sm leading-relaxed text-body-soft">
                        <p className="font-medium text-body">Ce que cette démonstration ne fait pas</p>
                        <p className="mt-1">
                          Elle ne remplit pas les champs de connexion, ne publie pas de mot de passe
                          et ne contourne aucune permission. Le compte utilisé doit exister dans
                          l’installation locale.
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <button type="button" onClick={() => setStep(1)} className="inline-flex items-center gap-2 rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white hover:bg-brand-800">
                          Continuer vers les machines <Icon name="arrow-right" className="h-4 w-4" />
                        </button>
                        <Link href="/connexion/" className="inline-flex items-center gap-2 rounded-lg border border-line px-4 py-2 text-sm text-body-soft hover:bg-surface-sunken">
                          Connexion classique
                        </Link>
                      </div>
                    </div>
                  )}

                  {step === 1 && (
                    <div className="space-y-5">
                      {!environmentReady && (
                        <div className="rounded-xl border border-warning/30 bg-warning-soft p-4">
                          <p className="text-sm font-medium text-body">L’environnement isolé n’existe pas encore.</p>
                          <p className="mt-1 text-sm leading-relaxed text-body-soft">
                            La préparation crée uniquement la machine DEMO-01, un patient marqué
                            « DÉMONSTRATION » et sa séance active. Aucune séance clinique existante
                            n’est modifiée.
                          </p>
                          <button type="button" onClick={prepareDemo} disabled={setupBusy} className="mt-3 inline-flex items-center gap-2 rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-60">
                            <Icon name={setupBusy ? 'refresh' : 'plus'} className={`h-4 w-4 ${setupBusy ? 'animate-spin' : ''}`} />
                            {setupBusy ? 'Préparation…' : 'Préparer la démonstration'}
                          </button>
                        </div>
                      )}

                      <div className="overflow-x-auto rounded-xl border border-line">
                        <table className="w-full text-left text-sm">
                          <thead className="bg-surface-sunken text-xs text-body-faint">
                            <tr>
                              <th className="px-3 py-2.5 font-medium">Machine</th>
                              <th className="px-3 py-2.5 font-medium">Statut</th>
                              <th className="px-3 py-2.5 font-medium">Séance active</th>
                              <th className="px-3 py-2.5 font-medium">Dernière communication</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-line">
                            {(overview?.machines || []).map((machine) => (
                              <tr key={machine.id} className={machine.is_demo ? 'bg-brand-50/50 dark:bg-brand-950/20' : ''}>
                                <td className="px-3 py-3">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="font-medium text-body">{machine.machine_id}</span>
                                    {machine.is_demo && <Badge label="Démo" tone="brand" dot />}
                                  </div>
                                  <p className="mt-0.5 text-xs text-body-faint">{machine.model} · {machine.location || 'Lieu non renseigné'}</p>
                                </td>
                                <td className="px-3 py-3 text-body-soft">{machine.status}</td>
                                <td className="px-3 py-3 text-body-soft">{machine.active_session?.patient || '—'}</td>
                                <td className="px-3 py-3 text-body-soft">{machine.last_communication ? ageLabel(machine.last_communication) : 'Aucune mesure'}</td>
                              </tr>
                            ))}
                            {!overview?.machines?.length && (
                              <tr><td colSpan="4" className="px-3 py-8 text-center text-body-faint">Aucune machine lue en base.</td></tr>
                            )}
                          </tbody>
                        </table>
                      </div>

                      <div className="rounded-xl border border-line bg-surface-sunken p-4 text-sm leading-relaxed text-body-soft">
                        La machine <span className="font-medium text-body">DEMO-01</span> est la seule
                        autorisée pour les scénarios. Le topic est construit côté serveur à partir
                        de cette machine ; le navigateur ne fournit jamais de topic.
                      </div>
                    </div>
                  )}

                  {step === 2 && (
                    <div className="space-y-5">
                      {session ? (
                        <>
                          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                            <StatCard label="Patient" value={session.patient || '—'} hint="Identité explicitement simulée" icon="user" tone="warn" />
                            <StatCard label="Séance" value={session.status} hint={`${session.session_date || '—'} · ${session.start_hour || '—'}`} icon="calendar" tone="brand" />
                            <StatCard label="Durée" value={`${session.duration ?? '—'} h`} hint={`Intervalle image : ${session.debit ?? '—'} s`} icon="clock" />
                            <StatCard label="Mesures" value={session.measurements_count ?? 0} hint={`${session.alerts_count ?? 0} alerte(s) liée(s)`} icon="database" />
                          </div>
                          <div className="rounded-xl border border-line bg-surface-sunken p-4">
                            <p className="text-xs font-medium uppercase tracking-wide text-body-faint">Marquage</p>
                            <p className="mt-1 text-sm leading-relaxed text-body-soft">{session.notes || 'Séance de démonstration'}</p>
                          </div>
                          <div>
                            <p className="mb-2 text-xs font-medium uppercase tracking-wide text-body-faint">Seuils réellement configurés</p>
                            <div className="grid gap-2 sm:grid-cols-2">
                              {Object.entries(session.thresholds || {}).map(([key, threshold]) => (
                                <div key={key} className="rounded-lg border border-line px-3 py-2.5 text-xs">
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="font-medium text-body">{threshold.label}</span>
                                    <span className="text-body-faint">{threshold.unit}</span>
                                  </div>
                                  <p className="mt-1 text-body-soft">
                                    min {fmt(threshold.min)} · max {fmt(threshold.max)} · critique {fmt(threshold.critical_low)} / {fmt(threshold.critical_high)}
                                  </p>
                                </div>
                              ))}
                            </div>
                            <p className="mt-2 text-xs text-body-faint">
                              Ces seuils ne sont pas modifiés par la démonstration. Le moteur déterministe les applique.
                            </p>
                          </div>
                        </>
                      ) : (
                        <EmptyState
                          title="Aucune séance active"
                          body="Préparez l’environnement de démonstration, puis rechargez cette étape."
                          icon="calendar"
                          action={<button type="button" onClick={prepareDemo} disabled={setupBusy} className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-60">{setupBusy ? 'Préparation…' : 'Préparer'}</button>}
                        />
                      )}
                    </div>
                  )}

                  {step === 3 && (
                    <div className="space-y-5">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge label={measurementStatus(latest).label} tone={measurementStatus(latest).tone} dot />
                        <span className="text-xs text-body-faint">
                          Dernière synchronisation : {overview?.last_update ? ageLabel(overview.last_update) : '—'}
                        </span>
                        <button type="button" onClick={() => refresh()} className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-xs text-body-soft hover:bg-surface-sunken">
                          <Icon name="refresh" className="h-3.5 w-3.5" /> Rafraîchir
                        </button>
                      </div>
                      <MetricGrid measurement={latest} />
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div className="rounded-xl border border-line p-4">
                          <p className="text-xs text-body-faint">Provenance</p>
                          <p className="mt-1 text-sm text-body">Source : {latest?.source || '—'}</p>
                          <p className="text-sm text-body">Validation : {latest?.status_validation || '—'}</p>
                          <p className="text-sm text-body">Extraction : {latest?.extraction_status || '—'}</p>
                          <p className="mt-1 break-all text-xs text-body-faint">Message : {latest?.message_id || '—'}</p>
                        </div>
                        <div className="rounded-xl border border-line p-4">
                          <p className="text-xs text-body-faint">Dernière mesure</p>
                          <p className="mt-1 text-sm text-body">{latest ? formatDateTime(latest.timestamp) : 'Aucune mesure pour DEMO-01.'}</p>
                          <p className="mt-1 text-sm text-body-soft">{latest ? `${latest.alert_count} alerte(s)` : 'Lancez une télémétrie pour alimenter la surveillance.'}</p>
                        </div>
                      </div>
                      <div>
                        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-body-faint">Alertes récentes de la démonstration</p>
                        <AlertsList alerts={alerts.slice(0, 4)} empty="Aucune alerte enregistrée pour la démonstration." />
                      </div>
                    </div>
                  )}

                  {step === 4 && (
                    <div className="space-y-5">
                      <div className="rounded-xl border border-line bg-surface-sunken p-4 text-sm leading-relaxed text-body-soft">
                        Le bouton publie un payload fixe (<span className="font-medium text-body">PA 120</span>,
                        Qb 260) sur <span className="font-mono text-xs">dialysis/machine/DEMO-01</span>.
                        Le serveur choisit le topic, la machine et l’identifiant unique. Le résultat
                        ci-dessous est relu en base, jamais fabriqué par le navigateur.
                      </div>
                      <button type="button" onClick={() => runScenario('normal')} disabled={Boolean(busyAction) || !environmentReady} className="inline-flex items-center gap-2 rounded-lg bg-brand-700 px-4 py-2.5 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-60">
                        <Icon name={busyAction === 'normal' ? 'refresh' : 'activity'} className={`h-4 w-4 ${busyAction === 'normal' ? 'animate-spin' : ''}`} />
                        {busyAction === 'normal' ? 'Mesure en cours…' : 'Envoyer une mesure normale'}
                      </button>
                      <RunResult run={runs.normal} empty="Aucun envoi normal pour cette session. Le bouton ci-dessus appellera réellement le backend." />
                    </div>
                  )}

                  {step === 5 && (
                    <div className="space-y-5">
                      <div className="rounded-xl border border-critical/30 bg-critical-soft p-4 text-sm leading-relaxed text-body-soft">
                        Le scénario critique envoie une <span className="font-medium text-body">PA de 240 mmHg</span>.
                        Avec le seuil critique à 200 mmHg, le moteur déterministe doit créer une
                        alerte <span className="font-medium text-body">RED / critical_max</span>. Une alerte
                        n’est jamais décidée par l’IA.
                      </div>
                      <button type="button" onClick={() => runScenario('critical')} disabled={Boolean(busyAction) || !environmentReady} className="inline-flex items-center gap-2 rounded-lg bg-critical px-4 py-2.5 text-sm font-medium text-white hover:opacity-90 disabled:opacity-60">
                        <Icon name={busyAction === 'critical' ? 'refresh' : 'alert-triangle'} className={`h-4 w-4 ${busyAction === 'critical' ? 'animate-spin' : ''}`} />
                        {busyAction === 'critical' ? 'Traitement en cours…' : 'Simuler une alerte critique'}
                      </button>
                      <RunResult run={runs.critical} empty="Aucun scénario critique lancé. L’alerte ne sera affichée qu’après création réelle en base." />
                      {runs.critical?.status === 'completed' && !criticalAlerts(runs.critical.alerts).length && openCritical.length > 0 && (
                        <div className="rounded-xl border border-warning/30 bg-warning-soft p-3.5 text-xs leading-relaxed text-body-soft">
                          <p className="font-medium text-body">Cooldown de 15 min actif</p>
                          <p className="mt-1">
                            La nouvelle mesure est persistée, mais une alerte critique est déjà ouverte pour cette séance.
                            Elle est conservée pour éviter les doublons ; la voici telle qu’elle est en base.
                          </p>
                          <div className="mt-2.5">
                            <AlertsList alerts={openCritical.slice(0, 1)} />
                          </div>
                        </div>
                      )}
                      {runs.critical?.status === 'completed' && !criticalAlerts(runs.critical.alerts).length && openCritical.length === 0 && (
                        <p className="rounded-lg border border-warning/30 bg-warning-soft p-3 text-xs text-body-soft">
                          La mesure est persistée mais aucune alerte critique n’a été créée et aucune alerte ouverte
                          n’est rattachée à cette séance. Vérifiez les seuils configurés.
                        </p>
                      )}
                    </div>
                  )}

                  {step === 6 && (
                    <div className="space-y-5">
                      <div className="rounded-xl border border-line bg-surface-sunken p-4 text-sm leading-relaxed text-body-soft">
                        Deux entrées sont disponibles : le JPEG de référence
                        <span className="font-mono text-xs"> data/evaluation/synthetic/synth_05.jpg</span>
                        et un fichier local JPEG/PNG. L’image part en base64 vers MQTT, puis le
                        listener appelle le service IA. Les champs extraits sont affichés tels
                        quels, avec leur statut de validation.
                      </div>
                      <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
                        <div className="space-y-3">
                          <div className="overflow-hidden rounded-xl border border-line bg-surface-sunken">
                            {imagePreview ? (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img src={imagePreview} alt="Aperçu de l’image envoyée au pipeline OCR" className="h-48 w-full object-contain" />
                            ) : (
                              <div className="grid h-48 place-items-center text-sm text-body-faint">
                                <span className="flex flex-col items-center gap-2">
                                  <Icon name="image" className="h-7 w-7" />
                                  Aucune image sélectionnée
                                </span>
                              </div>
                            )}
                          </div>
                          <div className="flex flex-wrap gap-2">
                            <button type="button" onClick={() => submitImage(null)} disabled={Boolean(busyAction) || !environmentReady} className="inline-flex items-center gap-2 rounded-lg bg-brand-700 px-3.5 py-2 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-60">
                              <Icon name={busyAction === 'image' ? 'refresh' : 'sparkles'} className={`h-4 w-4 ${busyAction === 'image' ? 'animate-spin' : ''}`} />
                              {busyAction === 'image' ? 'OCR en cours…' : 'Image synthétique synth_05.jpg'}
                            </button>
                            <label className={`inline-flex cursor-pointer items-center gap-2 rounded-lg border border-line px-3.5 py-2 text-sm text-body-soft hover:bg-surface-sunken ${busyAction ? 'pointer-events-none opacity-60' : ''}`}>
                              <Icon name="upload" className="h-4 w-4" />
                              Importer un JPEG/PNG
                              <input type="file" accept="image/jpeg,image/png,.jpg,.jpeg,.png" onChange={onFileSelected} className="sr-only" />
                            </label>
                          </div>
                          <p className="text-xs leading-relaxed text-body-faint">
                            L’upload ne quitte pas le navigateur avant l’envoi ; la taille maximale
                            est contrôlée côté serveur.
                          </p>
                        </div>
                        <div className="min-w-0 space-y-3">
                          <RunResult
                            run={runs.image}
                            empty="Aucune image envoyée. Le résultat OCR ne sera affiché qu’après persistance."
                            columns="sm:grid-cols-2"
                            meta={
                              runs.image?.measurement ? (
                                <div className="flex flex-wrap items-center gap-2 text-xs text-body-faint">
                                  <Badge
                                    label={`Extraction ${runs.image.measurement.extraction_status || '—'}`}
                                    tone={runs.image.measurement.extraction_status === 'OK' ? 'ok' : 'warn'}
                                  />
                                  <span>Source : {runs.image.measurement.extraction_source || '—'}</span>
                                  <span>Modèle : {runs.image.measurement.extraction_model || '—'}</span>
                                  <span>
                                    {runs.image.measurement.extraction_latency_ms
                                      ? `${runs.image.measurement.extraction_latency_ms} ms`
                                      : 'Latence non mesurée'}
                                  </span>
                                  {runs.image.measurement.image_url && (
                                    <a href={runs.image.measurement.image_url} target="_blank" rel="noreferrer" className="text-brand-700 hover:underline dark:text-brand-300">
                                      Ouvrir l’image justificative
                                    </a>
                                  )}
                                </div>
                              ) : null
                            }
                          />
                        </div>
                      </div>
                    </div>
                  )}

                  {step === 7 && (
                    <div className="space-y-5">
                      <div className="grid gap-4 xl:grid-cols-2">
                        <div className="min-w-0">
                          <div className="mb-2 flex items-center justify-between gap-2">
                            <p className="text-xs font-medium uppercase tracking-wide text-body-faint">Mesures de démonstration</p>
                            <span className="text-xs text-body-faint">{measurements.length} affichée(s)</span>
                          </div>
                          <div className="overflow-x-auto rounded-xl border border-line">
                            <table className="w-full text-left text-xs sm:text-sm">
                              <thead className="bg-surface-sunken text-xs text-body-faint">
                                <tr><th className="px-3 py-2.5 font-medium">Heure</th><th className="px-3 py-2.5 font-medium">PA</th><th className="px-3 py-2.5 font-medium">Source</th><th className="px-3 py-2.5 font-medium">Statut</th></tr>
                              </thead>
                              <tbody className="divide-y divide-line">
                                {measurements.slice(0, 10).map((measurement) => (
                                  <tr key={measurement.id}>
                                    <td className="px-3 py-3 text-body-soft">{formatTime(measurement.timestamp)}</td>
                                    <td className="px-3 py-3 tabular-nums text-body">{fmt(measurement.metrics?.PA)}</td>
                                    <td className="px-3 py-3 text-body-soft">{measurement.source || '—'}</td>
                                    <td className="px-3 py-3"><Badge label={measurementStatus(measurement).label} tone={measurementStatus(measurement).tone} /></td>
                                  </tr>
                                ))}
                                {!measurements.length && <tr><td colSpan="4" className="px-3 py-8 text-center text-body-faint">Aucune mesure persistée.</td></tr>}
                              </tbody>
                            </table>
                          </div>
                        </div>
                        <div className="min-w-0">
                          <div className="mb-2 flex items-center justify-between gap-2">
                            <p className="text-xs font-medium uppercase tracking-wide text-body-faint">Alertes de démonstration</p>
                            <span className="text-xs text-body-faint">{alerts.length} affichée(s)</span>
                          </div>
                          <div className="space-y-2">
                            {alerts.slice(0, 4).map((alert) => (
                              <div key={alert.id} className="rounded-lg border border-line p-3 text-xs">
                                <div className="flex flex-wrap items-center gap-2">
                                  <Badge label={severityLabel(alert.severity)} tone={severityTone(alert.severity)} dot />
                                  <span className="text-body-faint">{alert.parameter_label || alert.parameter}</span>
                                </div>
                                <p className="mt-1.5 text-body">{alert.message}</p>
                                <p className="mt-1 text-body-faint">{formatDateTime(alert.timestamp)} · {alert.status}</p>
                              </div>
                            ))}
                            {!alerts.length && <div className="rounded-lg border border-dashed border-line p-4 text-xs text-body-faint">Aucune alerte persistée.</div>}
                          </div>
                        </div>
                      </div>

                      <div>
                        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-body-faint">Événements techniques récents</p>
                        <div className="max-h-72 space-y-2 overflow-y-auto rounded-xl border border-line bg-surface-sunken p-3">
                          {(overview?.events || []).slice(0, 8).map((event) => (
                            <div key={event.id} className="flex items-start gap-2.5 text-xs">
                              <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-500" />
                              <div className="min-w-0">
                                <p className="text-body"><span className="font-medium">{event.event_type}</span> · {event.message}</p>
                                <p className="mt-0.5 text-body-faint">{formatDateTime(event.created_at)} · {event.component || 'composant inconnu'} · {event.severity}</p>
                              </div>
                            </div>
                          ))}
                          {!overview?.events?.length && <p className="text-xs text-body-faint">Aucun événement technique.</p>}
                        </div>
                      </div>
                      <button type="button" onClick={() => refresh()} className="inline-flex items-center gap-2 rounded-lg border border-line px-3.5 py-2 text-sm text-body-soft hover:bg-surface-sunken">
                        <Icon name="refresh" className="h-4 w-4" /> Rafraîchir l’historique
                      </button>
                    </div>
                  )}

                  {step === 8 && (
                    <div className="space-y-5">
                      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                        <StatCard label="Séances en cours" value={dashboard?.active_sessions ?? '—'} hint="Toutes machines" icon="monitor-heart" tone="brand" />
                        <StatCard label="Alertes ouvertes" value={dashboard?.active_alerts ?? '—'} hint="NEW + ACK" icon="alert-triangle" tone="crit" />
                        <StatCard label="Machines disponibles" value={dashboard?.available_machines ?? '—'} hint={`${dashboard?.machines_total ?? '—'} machine(s) au total`} icon="server" tone="ok" />
                        <StatCard label="Mesures démo" value={dashboard?.demo_measurements ?? '—'} hint="Persistées sur DEMO-01" icon="database" tone="neutral" />
                        <StatCard label="Alertes démo" value={dashboard?.demo_alerts ?? '—'} hint="Créées par les seuils" icon="alert-circle" tone="warn" />
                        <StatCard label="Patients suivis" value={dashboard?.patients_count ?? '—'} hint="Base réelle, dont patient démo" icon="users" tone="neutral" />
                      </div>
                      <div>
                        <div className="mb-2 flex items-center justify-between gap-2">
                          <p className="text-xs font-medium uppercase tracking-wide text-body-faint">Série PA réelle</p>
                          <span className="text-xs text-body-faint">{dashboard?.demo_series?.length || 0} point(s)</span>
                        </div>
                        <TrendChart series={dashboard?.demo_series || []} />
                      </div>
                      <p className="text-xs leading-relaxed text-body-faint">
                        Les KPI sont calculés par Django à chaque lecture. Aucun chiffre de démonstration
                        n’est codé en dur dans l’interface.
                      </p>
                    </div>
                  )}

                  {step === 9 && (
                    <SecurityPanel profile={profile} security={security} onRun={runSecurityChecks} />
                  )}

                  <div className="mt-7 flex flex-wrap items-center gap-2 border-t border-line pt-5">
                    <button type="button" onClick={() => setStep((value) => Math.max(0, value - 1))} disabled={step === 0} className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3.5 py-2 text-sm text-body-soft hover:bg-surface-sunken disabled:opacity-40">
                      <Icon name="arrow-left" className="h-4 w-4" /> Précédent
                    </button>
                    <button type="button" onClick={() => setStep((value) => Math.min(STEPS.length - 1, value + 1))} disabled={step === STEPS.length - 1} className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-brand-700 px-3.5 py-2 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-40">
                      Étape suivante <Icon name="arrow-right" className="h-4 w-4" />
                    </button>
                  </div>
                </>
              )}
            </div>
          </section>
        </div>

        <p className="mt-6 text-center text-xs leading-relaxed text-body-faint">
          Démonstration technique — aucune validation clinique. Données simulées et isolées.
          Procédure et limites détaillées dans <span className="font-mono">docs/INTERACTIVE_DEMO_GUIDE.md</span>.
        </p>
      </main>
    </PageShell>
  );
}

const DEMO_MACHINE_LABEL = 'DEMO-01';

export function DemoExperience() {
  const [authState, setAuthState] = useState('loading');
  const [profile, setProfile] = useState(null);
  const [authError, setAuthError] = useState('');

  const loadProfile = useCallback(async () => {
    setAuthState('loading');
    try {
      const payload = await apiRequest('/api/profile/', { timeoutMs: 10000 });
      setProfile(payload.data || payload.user || payload);
      setAuthState('authenticated');
      setAuthError('');
    } catch (error) {
      if (error.status === 401) {
        setProfile(null);
        setAuthState('anonymous');
        return;
      }
      setAuthError(error.message || 'Session illisible.');
      setAuthState('error');
    }
  }, []);

  useEffect(() => {
    loadProfile();
  }, [loadProfile]);

  const onSessionExpired = useCallback(() => {
    setProfile(null);
    setAuthState('anonymous');
  }, []);

  async function onLoginSuccess(user) {
    setProfile(user);
    setAuthState('authenticated');
    setAuthError('');
  }

  async function logout() {
    try {
      await apiRequest('/api/logout/', { method: 'POST' });
    } catch {
      /* la session est abandonnée côté client même si l'appel échoue */
    }
    setProfile(null);
    setAuthState('anonymous');
  }

  if (authState === 'loading') {
    return (
      <PageShell>
        <main className="grid min-h-[60vh] place-items-center px-4">
          <p className="flex items-center gap-2 text-sm text-body-faint">
            <Icon name="refresh" className="h-4 w-4 animate-spin" /> Vérification de la session…
          </p>
        </main>
      </PageShell>
    );
  }

  if (authState === 'anonymous') {
    return <LoginGate onSuccess={onLoginSuccess} />;
  }

  if (authState === 'error') {
    return (
      <AuthMessage title="Session indisponible" body={authError || 'La vérification de session a échoué.'}>
        <button type="button" onClick={loadProfile} className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white">Réessayer</button>
        <Link href="/connexion/" className="rounded-lg border border-line px-4 py-2 text-sm text-body-soft">Connexion</Link>
      </AuthMessage>
    );
  }

  if (!profile) {
    return (
      <AuthMessage title="Profil introuvable" body="La session ne renvoie aucun profil. Reconnectez-vous.">
        <Link href="/connexion/" className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white">Se connecter</Link>
      </AuthMessage>
    );
  }

  if (!CLINICAL_ROLES.has(roleSlug(profile))) {
    return (
      <AuthMessage
        title="Rôle non autorisé pour la démonstration"
        body={`Le rôle « ${profile.role || 'inconnu'} » n’a pas accès aux données de soin. Les scénarios de démonstration sont réservés aux rôles Admin, Docteur et Infirmier.`}
      >
        <Link href="/" className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white">Retour à l’accueil</Link>
        <button type="button" onClick={logout} className="rounded-lg border border-line px-4 py-2 text-sm text-body-soft">Déconnexion</button>
      </AuthMessage>
    );
  }

  if (profile.first_login) {
    return (
      <AuthMessage
        title="Changement de mot de passe requis"
        body="Ce compte est encore en première connexion. Le système n’autorise pas la démonstration avant le renouvellement du mot de passe."
      >
        <Link href="/profile/" className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white">Ouvrir mon profil</Link>
        <button type="button" onClick={logout} className="rounded-lg border border-line px-4 py-2 text-sm text-body-soft">Déconnexion</button>
      </AuthMessage>
    );
  }

  return <DemoWorkspace profile={profile} onLogout={logout} onSessionExpired={onSessionExpired} />;
}
