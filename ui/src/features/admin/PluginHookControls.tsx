import { useQueryClient } from "@tanstack/react-query";
import { BellOff, BellRing, CircleX, RotateCcw } from "lucide-react";

import {
  getListAdminPluginHooksQueryKey,
  useListAdminPluginHooks,
  useResetAdminPluginHook,
  useUpdateAdminPluginHook,
  type ListAdminPluginHooksQueryResult,
} from "@/client/admin/admin";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime, toTimestampMs } from "@/lib/utils/datetime";
import type { PluginHookSetting, UpdatePluginHookRequest } from "@/schemas";

import {
  currentEvents,
  groupHookEvents,
  selectableEvents,
  withEventsSelected,
  type HookEventCategory,
} from "./pluginHookEvents";

const MUTE_OPTIONS = [
  { label: "Mute 30m", minutes: 30 },
  { label: "Mute 1h", minutes: 60 },
];
const MIN_REFETCH_MS = 5_000;
const MAX_REFETCH_MS = 60 * 60_000;

/** Time until the next mute ends, so an open page shows that delivery resumed. */
function nextMuteEnd(hooks: PluginHookSetting[] | undefined): number | false {
  const ends = (hooks ?? [])
    .filter((hook) => hook.is_muted)
    .map((hook) => toTimestampMs(hook.muted_until) - Date.now() + 1_000);
  if (ends.length === 0) return false;
  return Math.min(Math.max(Math.min(...ends), MIN_REFETCH_MS), MAX_REFETCH_MS);
}

/** Runtime delivery controls of the event hooks one enabled plugin declares. */
export function PluginHookControls({ pluginId }: { pluginId: string }) {
  const { data, isLoading, isError } = useListAdminPluginHooks({
    query: { refetchInterval: (query) => nextMuteEnd(query.state.data?.data.hooks) },
  });
  const hooks = data?.data.hooks.filter((hook) => hook.plugin_id === pluginId);

  return (
    <div className="mt-4 border-t border-base-300 pt-4">
      <h5 className="text-sm font-medium">Event delivery</h5>
      <p className="mt-1 text-xs text-base-content/60">
        Filters what QDash sends to the plugin, within seconds and without a restart. Credentials
        and the plugin&apos;s own defaults stay in the deployment configuration (plugins.yaml and
        environment variables).
      </p>
      {isLoading ? (
        <span
          role="status"
          className="loading loading-spinner loading-sm mt-3"
          aria-label="Loading delivery controls"
        />
      ) : hooks === undefined ? (
        <div role="alert" className="alert alert-error alert-soft mt-3">
          <span>Failed to load delivery controls</span>
        </div>
      ) : (
        <>
          {isError ? (
            <div role="alert" className="alert alert-error alert-soft mt-3">
              <span>Failed to refresh delivery controls; showing the last loaded settings</span>
            </div>
          ) : null}
          <ul className="mt-3 space-y-3">
            {hooks.map((hook) => (
              <HookItem key={hook.hook_name} hook={hook} />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function HookItem({ hook }: { hook: PluginHookSetting }) {
  const queryClient = useQueryClient();
  // Keep the saved settings even if the refetch fails; a later save builds on the cached ones.
  const onSuccess = ({ data: saved }: { data: PluginHookSetting }) => {
    queryClient.setQueryData<ListAdminPluginHooksQueryResult>(
      getListAdminPluginHooksQueryKey(),
      (cached) =>
        cached && {
          ...cached,
          data: {
            hooks: cached.data.hooks.map((item) =>
              item.plugin_id === saved.plugin_id && item.hook_name === saved.hook_name
                ? saved
                : item,
            ),
          },
        },
    );
  };
  // Returning the refetch keeps the mutation pending until the stored settings are shown.
  const onSettled = () =>
    queryClient.invalidateQueries({ queryKey: getListAdminPluginHooksQueryKey() });
  const update = useUpdateAdminPluginHook({ mutation: { onSuccess, onSettled } });
  const reset = useResetAdminPluginHook({ mutation: { onSuccess, onSettled } });
  const isSaving = update.isPending || reset.isPending;
  const error = update.error ?? reset.error;
  const target = { pluginId: hook.plugin_id, hookName: hook.hook_name };

  const save = (changes: Partial<UpdatePluginHookRequest>) => {
    reset.reset();
    update.mutate({
      ...target,
      data: {
        enabled: hook.enabled,
        muted_until: hook.is_muted ? hook.muted_until : null,
        events: currentEvents(hook),
        ...changes,
      },
    });
  };
  const resetToDefault = () => {
    update.reset();
    reset.mutate(target);
  };
  const mute = (minutes: number) =>
    save({ muted_until: new Date(Date.now() + minutes * 60_000).toISOString() });
  const selectEvents = (events: string[], selected: boolean) =>
    save({ events: withEventsSelected(hook, events, selected) });

  // Show the requested settings while they are saved; a failed save falls back to the stored ones.
  const pending = update.isPending ? update.variables.data : undefined;
  const enabled = pending?.enabled ?? hook.enabled;
  const events = pending ? pending.events : hook.events;

  return (
    <li>
      <section
        aria-label={`Delivery to ${hook.hook_name}`}
        aria-busy={isSaving}
        className="space-y-4 rounded-box border border-base-300 p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h6 className="font-mono text-sm break-all">{hook.hook_name}</h6>
            {hook.is_overridden ? (
              <span className="badge badge-soft badge-info badge-sm">Overridden</span>
            ) : null}
            {isSaving ? (
              <span
                role="status"
                className="loading loading-spinner loading-xs"
                aria-label="Saving"
              />
            ) : null}
          </div>
          {hook.is_overridden ? (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={resetToDefault}
              disabled={isSaving}
            >
              <RotateCcw data-icon="inline-start" aria-hidden="true" />
              Reset to default
            </button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <label className="choice-field text-sm">
            <input
              type="checkbox"
              role="switch"
              className="toggle toggle-sm"
              checked={enabled}
              onChange={(event) => save({ enabled: event.target.checked })}
              disabled={isSaving}
            />
            <span>Delivery enabled</span>
          </label>
          <div className="flex flex-wrap items-center gap-2">
            {hook.is_muted ? (
              <>
                <span className="badge badge-soft badge-warning badge-sm">
                  Muted until {formatDateTime(hook.muted_until, "yyyy-MM-dd HH:mm")}
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => save({ muted_until: null })}
                  disabled={isSaving}
                >
                  <BellRing data-icon="inline-start" aria-hidden="true" />
                  Unmute
                </button>
              </>
            ) : (
              MUTE_OPTIONS.map(({ label, minutes }) => (
                <button
                  key={minutes}
                  type="button"
                  className="btn btn-sm"
                  onClick={() => mute(minutes)}
                  disabled={isSaving || !enabled}
                >
                  <BellOff data-icon="inline-start" aria-hidden="true" />
                  {label}
                </button>
              ))
            )}
          </div>
        </div>

        {error ? (
          <div role="alert" className="alert alert-error alert-soft">
            <span>{getApiErrorMessage(error, "Failed to save the delivery settings")}</span>
          </div>
        ) : null}

        <div className="grid gap-4 lg:grid-cols-2">
          {groupHookEvents(selectableEvents(hook)).map((category) => (
            <EventCategory
              key={category.label}
              category={category}
              selected={events ?? null}
              disabled={isSaving}
              onSelect={selectEvents}
            />
          ))}
        </div>

        {hook.updated_at ? (
          <p className="text-xs text-base-content/60">
            Changed {formatDateTime(hook.updated_at, "yyyy-MM-dd HH:mm")}
            {hook.updated_by ? ` by ${hook.updated_by}` : null}
          </p>
        ) : null}
      </section>
    </li>
  );
}

type EventCategoryProps = {
  category: HookEventCategory;
  /** Delivered event types; null delivers all of them. */
  selected: string[] | null;
  disabled: boolean;
  onSelect: (events: string[], selected: boolean) => void;
};

function EventCategory({ category, selected, disabled, onSelect }: EventCategoryProps) {
  const isSelected = (name: string) => selected?.includes(name) ?? true;
  const names = category.events.map(({ name }) => name);
  const count = names.filter(isSelected).length;
  const allSelected = count === names.length;
  return (
    <fieldset className="min-w-0">
      <legend className="sr-only">{category.label} events</legend>
      <label className="choice-field text-sm font-medium">
        <input
          type="checkbox"
          className="checkbox checkbox-sm"
          checked={allSelected}
          ref={(input) => {
            if (input) input.indeterminate = count > 0 && !allSelected;
          }}
          onChange={() => onSelect(names, !allSelected)}
          disabled={disabled}
        />
        <span>
          All {category.label} events{" "}
          <span className="font-normal text-base-content/60">
            ({count} of {names.length})
          </span>
        </span>
      </label>
      <ul className="mt-2 ml-3 space-y-2 border-l border-base-300 pl-4">
        {category.events.map(({ name, label, description, isFailure }) => (
          <li key={name}>
            <label className="choice-field text-sm">
              <input
                type="checkbox"
                className="checkbox checkbox-sm"
                checked={isSelected(name)}
                onChange={(event) => onSelect([name], event.target.checked)}
                disabled={disabled}
              />
              <span>
                <span className="flex flex-wrap items-center gap-x-2">
                  {isFailure ? (
                    <CircleX aria-hidden="true" className="size-4 shrink-0 text-error" />
                  ) : null}
                  {label ? <span>{label}</span> : null}
                  <span className="font-mono text-xs break-all text-base-content/60">{name}</span>
                </span>
                {description ? (
                  <span className="block text-xs text-base-content/60">{description}</span>
                ) : null}
              </span>
            </label>
          </li>
        ))}
      </ul>
    </fieldset>
  );
}
