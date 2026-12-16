import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { campaignEpoch, onCampaignReset } from "../../../shared/api/campaign-context.ts";
import {
  cancelUvttPreview,
  confirmUvttImport,
  MAX_UVTT_FILE_BYTES,
  previewUvtt,
  uvttPreviewImageUrl,
  type UvttPreviewResponse,
} from "../../../shared/api/uvtt.ts";
import { Button } from "../../../shared/ui/Button/Button.tsx";
import { Select } from "../../../shared/ui/Select/Select.tsx";
import { TextField } from "../../../shared/ui/TextField/TextField.tsx";
import type { SceneFolder } from "../../../shared/api/protocol.ts";
import "../../../shared/ui/Dialog/Dialog.css";
import "./UvttImportDialog.css";

type UvttImportDialogProps = {
  open: boolean;
  folders: SceneFolder[];
  onClose: () => void;
  onImported: (sceneId: string) => void;
};

function defaultSceneName(fileName: string): string {
  const base = fileName.replace(/\.(?:uvtt|dd2vtt|df2vtt)$/i, "").trim();
  return (base || "Импортированная сцена").slice(0, 200);
}

export function UvttImportDialog({ open, folders, onClose, onImported }: UvttImportDialogProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const confirmLockRef = useRef(false);
  const previewIdRef = useRef<string | null>(null);
  const dialogGenRef = useRef(0);

  const [preview, setPreview] = useState<UvttPreviewResponse | null>(null);
  const [sceneName, setSceneName] = useState("");
  const [folderId, setFolderId] = useState("");
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [imgError, setImgError] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);

  const busy = loadingPreview || confirming;

  const resetState = (discardServerPreview: boolean) => {
    dialogGenRef.current++;
    abortRef.current?.abort();
    abortRef.current = null;
    confirmLockRef.current = false;
    if (discardServerPreview && previewIdRef.current) {
      void cancelUvttPreview(previewIdRef.current);
    }
    previewIdRef.current = null;
    setPreview(null);
    setSceneName("");
    setFolderId("");
    setLoadingPreview(false);
    setConfirming(false);
    setError(null);
    setImgError(false);
    setSelectedFile(null);
    if (fileRef.current) fileRef.current.value = "";
  };

  useEffect(() => {
    return onCampaignReset(() => {
      resetState(false);
    });
  }, []);

  useEffect(() => {
    if (!open) return;
    const node = dialogRef.current;
    if (!node) return;
    node.showModal();
    return () => {
      const wasConfirming = confirmLockRef.current;
      resetState(!wasConfirming);
      if (node.open) node.close();
    };
  }, [open]);

  const loadFile = async (file: File) => {
    abortRef.current?.abort();
    if (previewIdRef.current) {
      void cancelUvttPreview(previewIdRef.current);
      previewIdRef.current = null;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    const gen = dialogGenRef.current;
    const epoch = campaignEpoch();
    setSelectedFile(file);
    setPreview(null);
    setError(null);
    setImgError(false);
    setSceneName(defaultSceneName(file.name));
    setLoadingPreview(true);
    try {
      const next = await previewUvtt(file, controller.signal);
      if (controller.signal.aborted || gen !== dialogGenRef.current || epoch !== campaignEpoch()) return;
      previewIdRef.current = next.preview_id;
      setPreview(next);
    } catch (reason) {
      if (controller.signal.aborted || gen !== dialogGenRef.current || epoch !== campaignEpoch()) return;
      setError(reason instanceof Error ? reason.message : "Не удалось разобрать UVTT");
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setLoadingPreview(false);
      }
    }
  };

  const handleClose = () => {
    if (confirming) return;
    resetState(true);
    onClose();
  };

  const handleConfirm = async () => {
    if (!preview || !preview.can_confirm || confirmLockRef.current || confirming || loadingPreview) return;
    const trimmed = sceneName.trim();
    if (!trimmed) {
      setError("Укажите название сцены");
      return;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    const gen = dialogGenRef.current;
    const epoch = campaignEpoch();
    confirmLockRef.current = true;
    setConfirming(true);
    setError(null);
    try {
      const result = await confirmUvttImport(
        {
          preview_id: preview.preview_id,
          name: trimmed,
          folder_id: folderId || null,
        },
        controller.signal,
      );
      if (controller.signal.aborted || gen !== dialogGenRef.current || epoch !== campaignEpoch()) return;
      previewIdRef.current = null;
      resetState(false);
      onImported(result.scene_id);
      onClose();
    } catch (reason) {
      if (controller.signal.aborted || gen !== dialogGenRef.current || epoch !== campaignEpoch()) return;
      setError(reason instanceof Error ? reason.message : "Не удалось импортировать сцену");
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      if (gen === dialogGenRef.current && epoch === campaignEpoch()) {
        confirmLockRef.current = false;
        setConfirming(false);
      }
    }
  };

  if (!open || typeof document === "undefined") return null;

  const folderOptions = [
    { value: "", label: "Без папки" },
    ...folders.map((f) => ({ value: f.id, label: f.name })),
  ];
  const validViewport = preview != null && preview.width > 0 && preview.height > 0;

  return createPortal(
    <dialog
      ref={dialogRef}
      className="ds-dialog uvtt-dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-busy={busy || undefined}
      onCancel={(e) => {
        e.preventDefault();
        handleClose();
      }}
    >
      <h3 className="ds-dialog-title" id={titleId}>
        Импорт карты UVTT (0.2 / 0.3)
      </h3>

      <div className="ds-dialog-body">
        <div className="side-row">
          <input
            ref={fileRef}
            type="file"
            accept=".uvtt,.dd2vtt,.df2vtt,application/json"
            hidden
            onChange={(e) => {
              const picked = e.currentTarget.files?.[0];
              e.currentTarget.value = "";
              if (picked) void loadFile(picked);
            }}
          />
          <Button
            type="button"
            disabled={confirming}
            onClick={() => fileRef.current?.click()}
          >
            {loadingPreview ? "Анализ UVTT…" : preview ? "Выбрать другой файл" : "Выбрать файл UVTT"}
          </Button>
          {selectedFile && <span className="muted">{selectedFile.name}</span>}
        </div>
        <p className="muted side-note">
          Форматы `.uvtt`, `.dd2vtt`, `.df2vtt` до {MAX_UVTT_FILE_BYTES / 1024 / 1024} МБ. Сцена не создаётся до подтверждения.
        </p>

        {error && (
          <div className="uvtt-blocking-box" role="alert">
            <p>{error}</p>
            {selectedFile && !preview && !loadingPreview && (
              <Button type="button" onClick={() => void loadFile(selectedFile)}>
                Повторить разбор
              </Button>
            )}
          </div>
        )}

        {preview && (
          <>
            {validViewport && !imgError && (
              <div className="uvtt-preview-stage">
                <div className="uvtt-preview-canvas">
                  <img
                    src={uvttPreviewImageUrl(preview)}
                    alt="Предпросмотр карты UVTT"
                    onError={() => setImgError(true)}
                  />
                  <svg
                    className="uvtt-preview-overlay"
                    viewBox={`0 0 ${preview.width} ${preview.height}`}
                    preserveAspectRatio="none"
                    aria-hidden="true"
                  >
                    {preview.walls.map((w, idx) => (
                      <line
                        key={idx}
                        x1={w.x1}
                        y1={w.y1}
                        x2={w.x2}
                        y2={w.y2}
                        stroke={w.kind === "door" ? (w.door_state === "open" ? "#34d399" : "#38bdf8") : "#f59e0b"}
                        strokeWidth={Math.max(2, preview.width / 220)}
                        strokeLinecap="round"
                      />
                    ))}
                    {preview.lights.map((light, idx) => (
                      <g key={`l-${idx}`} opacity={light.enabled ? 0.9 : 0.4}>
                        <circle
                          cx={light.x}
                          cy={light.y}
                          r={light.dim_radius}
                          fill="none"
                          stroke="#fde047"
                          strokeDasharray={`${Math.max(4, preview.width / 80)} ${Math.max(4, preview.width / 80)}`}
                          strokeWidth={Math.max(1.5, preview.width / 320)}
                        />
                        <circle
                          cx={light.x}
                          cy={light.y}
                          r={Math.max(4, preview.width / 120)}
                          fill="#fde047"
                        />
                      </g>
                    ))}
                  </svg>
                </div>
              </div>
            )}
            {imgError && (
              <p className="muted side-note" role="status">
                Изображение предпросмотра недоступно.
              </p>
            )}

            <div className="uvtt-meta-grid">
              <div className="uvtt-meta-item">
                <span>Размер сцены</span>
                <strong>{preview.width} × {preview.height} px</strong>
              </div>
              <div className="uvtt-meta-item">
                <span>Клетка сетки</span>
                <strong>{preview.grid_size} px</strong>
              </div>
              <div className="uvtt-meta-item">
                <span>Стены / двери</span>
                <strong>{preview.counts.walls} / {preview.counts.doors}</strong>
              </div>
              <div className="uvtt-meta-item">
                <span>Свет (активно)</span>
                <strong>{preview.counts.lights} ({preview.counts.enabled_lights})</strong>
              </div>
            </div>

            <div className="uvtt-fields">
              <TextField
                label="Название сцены"
                value={sceneName}
                maxLength={200}
                disabled={confirming}
                onChange={(e) => setSceneName(e.target.value)}
              />
              <Select
                label="Папка"
                value={folderId}
                options={folderOptions}
                disabled={confirming}
                onChange={(e) => setFolderId(e.target.value)}
              />
            </div>

            {preview.blocking_issues.length > 0 && (
              <div className="uvtt-blocking-box" role="alert">
                <strong>Импорт невозможен:</strong>
                <ul className="uvtt-report-list">
                  {preview.blocking_issues.map((issue, idx) => (
                    <li key={`${issue.code}-${idx}`}>
                      [{issue.code}] {issue.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {preview.warnings.length > 0 && (
              <div className="uvtt-warnings-box">
                <strong>Предупреждения потерь ({preview.warnings.length}):</strong>
                <ul className="uvtt-report-list">
                  {preview.warnings.map((warn, idx) => (
                    <li key={`${warn.code}-${idx}`}>
                      [{warn.disposition}:{warn.code}] {warn.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <details className="uvtt-warnings-box">
              <summary>Полный отчёт преобразования ({preview.loss_report.length})</summary>
              <ul className="uvtt-report-list">
                {preview.loss_report.map((entry, idx) => (
                  <li key={`${entry.code}-${idx}`}>
                    [{entry.disposition}] {entry.path || "/"} — {entry.reason}
                  </li>
                ))}
              </ul>
            </details>
          </>
        )}
      </div>

      <div className="ds-dialog-actions">
        <Button type="button" disabled={confirming} onClick={handleClose}>
          Отмена
        </Button>
        <Button
          type="button"
          variant="primary"
          disabled={busy || !preview || !preview.can_confirm || !sceneName.trim()}
          onClick={() => void handleConfirm()}
        >
          {confirming ? "Публикация…" : "Импортировать сцену"}
        </Button>
      </div>
    </dialog>,
    document.body,
  );
}
