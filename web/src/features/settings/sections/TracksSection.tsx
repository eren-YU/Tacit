import { useState } from "react";
import clsx from "clsx";
import { Plus, Trash2 } from "lucide-react";
import { api } from "../../../api/endpoints";
import { useResource } from "../../../api/resource";
import { Button, IconButton, Input } from "../../../components/ui";
import { t } from "../../../copy";
import { TRACK_PALETTE_10 } from "../../../lib/trackColors";
import type { TrackConfigItem } from "../../../types/api";
import type { SettingsSectionProps } from "../SettingsLayout";

function KeywordsEditor({
  keywords,
  ariaLabel,
  onCommit,
}: {
  keywords: string[];
  ariaLabel: string;
  onCommit: (next: string[]) => void;
}) {
  const [raw, setRaw] = useState(() => keywords.join(", "));
  const [editing, setEditing] = useState(false);

  const displayed = editing ? raw : keywords.join(", ");

  const commit = (text: string) => {
    const parsed = text
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    onCommit(parsed);
  };

  return (
    <Input
      label={t("settings.tracks.keywordsLabel")}
      aria-label={ariaLabel}
      placeholder="parquet, shard, eval"
      value={displayed}
      onFocus={() => {
        setRaw(keywords.join(", "));
        setEditing(true);
      }}
      onChange={(e) => {
        setRaw(e.target.value);
        commit(e.target.value);
      }}
      onBlur={() => {
        commit(raw);
        setEditing(false);
      }}
    />
  );
}

export function TracksSection({ draft, updateDraft }: SettingsSectionProps) {
  const usedRes = useResource("used-tracks", () => api.search.usedTracks(), { tags: ["tracks"] });
  const tracks = draft.tracks ?? [];
  const configuredKeys = new Set(tracks.map((tr) => tr.key.trim().toUpperCase()));
  const suggestions = (usedRes.data?.tracks ?? []).filter(
    (u) => !configuredKeys.has(u.key.trim().toUpperCase()),
  );

  const updateTrack = (idx: number, patch: Partial<TrackConfigItem>) => {
    updateDraft((prev) => ({
      ...prev,
      tracks: (prev.tracks ?? []).map((item, i) => (i === idx ? { ...item, ...patch } : item)),
    }));
  };

  const nextPalettePair = () => {
    const used = new Set(tracks.map((tr) => tr.color));
    return TRACK_PALETTE_10.find((p) => !used.has(p.color)) ?? TRACK_PALETTE_10[tracks.length % TRACK_PALETTE_10.length];
  };

  const addTrack = (preset?: Partial<TrackConfigItem>) => {
    const pair = nextPalettePair();
    const fallbackNum = tracks.length + 1;
    const item: TrackConfigItem = {
      key: preset?.key || `TRACK_${fallbackNum}`,
      label: preset?.label || `TRACK_${fallbackNum}`,
      zh: preset?.zh || `新分类 ${fallbackNum}`,
      color: preset?.color || pair.color,
      soft: preset?.soft || pair.soft,
      keywords: preset?.keywords ?? [],
    };
    updateDraft((prev) => ({ ...prev, tracks: [...(prev.tracks ?? []), item] }));
  };

  return (
    <div className="st-section">
      <section className="st-card">
        <div className="st-card__head">
          <div>
            <h2 className="st-card__title">{t("settings.sections.tracks")}</h2>
            <p className="st-card__sub">修改将在保存后应用于卡片标签与时间线配色。</p>
          </div>
          <Button size="sm" variant="secondary" icon={<Plus size={14} />} onClick={() => addTrack()}>
            {t("settings.tracks.addTrack")}
          </Button>
        </div>

        {tracks.length === 0 ? (
          <p className="st-card__sub">{t("common.empty")}</p>
        ) : (
          <div className="st-list">
            {tracks.map((tr, idx) => (
              <div key={idx} className="st-item" style={{ flexDirection: "column" }}>
                <div className="st-track-row" style={{ width: "100%" }}>
                  <Input
                    label={t("settings.tracks.keyLabel")}
                    mono
                    value={tr.key}
                    onChange={(e) =>
                      updateTrack(idx, { key: e.target.value.toUpperCase().replace(/\s+/g, "_") })
                    }
                  />
                  <Input
                    label="英文标签"
                    value={tr.label}
                    onChange={(e) => updateTrack(idx, { label: e.target.value })}
                  />
                  <Input
                    label={t("settings.tracks.nameLabel")}
                    value={tr.zh}
                    onChange={(e) => updateTrack(idx, { zh: e.target.value })}
                  />
                  <IconButton
                    size="md"
                    variant="danger"
                    aria-label={`${t("settings.tracks.deleteTrack")} ${tr.zh || tr.key}`}
                    onClick={() =>
                      updateDraft((prev) => ({
                        ...prev,
                        tracks: (prev.tracks ?? []).filter((_, i) => i !== idx),
                      }))
                    }
                  >
                    <Trash2 size={15} />
                  </IconButton>
                </div>

                <div className="st-grid" style={{ width: "100%", alignItems: "end" }}>
                  <KeywordsEditor
                    keywords={tr.keywords ?? []}
                    ariaLabel={`${tr.zh || tr.key} 关键词`}
                    onCommit={(next) => updateTrack(idx, { keywords: next })}
                  />
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <span className="ui-label">{t("settings.tracks.colorLabel")}</span>
                    <div className="st-swatch-row" role="group" aria-label={`${tr.zh || tr.key} 配色选择`}>
                      {TRACK_PALETTE_10.map((pair, pIdx) => {
                        const selected = tr.color === pair.color;
                        return (
                          <button
                            key={pair.color}
                            type="button"
                            className={clsx("st-swatch", selected && "is-selected")}
                            style={{ backgroundColor: pair.color }}
                            aria-label={`配色 ${pIdx + 1}`}
                            aria-pressed={selected}
                            onClick={() => updateTrack(idx, { color: pair.color, soft: pair.soft })}
                          />
                        );
                      })}
                    </div>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {suggestions.length > 0 && (
        <section className="st-card">
          <h2 className="st-card__title">{t("settings.tracks.usedSuggestions")}</h2>
          <div className="st-actions">
            {suggestions.map((u) => (
              <Button
                key={u.key}
                size="sm"
                variant="secondary"
                icon={<Plus size={13} />}
                onClick={() =>
                  addTrack({
                    key: u.key.toUpperCase(),
                    label: u.label || u.key,
                    zh: u.zh || u.key,
                    color: u.color,
                    soft: u.soft,
                  })
                }
              >
                {u.zh || u.key} ({u.count})
              </Button>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
