import ProtectedImage from '@/features/clinical-attachments/components/ProtectedImage';
import { getDriveImageStatus } from '@/api';
import { useState } from 'react';
import PropTypes from 'prop-types';
import { Upload, RefreshCw, ExternalLink, Trash2, FileText, File as FileIcon, Link2, Eye } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
    usePatientClinicalAttachmentLinks,
    useCreateClinicalAttachmentLink,
    useDeleteClinicalAttachmentLink,
} from '@/hooks/usePatientDetails';
import {
    buildAttachmentUrl,
    getPurposeLabel,
    DiagnosticImageLightbox,
    LinkClinicalAttachmentModal,
} from '@/features/clinical-attachments';

const PatientFiles = ({
    attachments = [],
    handleFileUpload,
    handleDeleteAttachment,
    loading,
    reloadAttachments,
    isError = false,
    isPollingStalled = false,
    patientId = null,
    patient = null,
    activeCareSession = null,
    workItems = [],
    attachmentLinks: propAttachmentLinks = null,
    onCreateAttachmentLink = null,
    onDeleteAttachmentLink = null,
}) => {
    const { t, i18n } = useTranslation();
    const isArabic = i18n?.language?.startsWith('ar');

    // Query links from hook if not supplied via props
    const { data: fetchedLinks = [], refetch: refetchLinks } = usePatientClinicalAttachmentLinks(
        patientId,
        {},
        { enabled: Boolean(patientId) && propAttachmentLinks === null }
    );
    const activeLinks = propAttachmentLinks !== null ? propAttachmentLinks : fetchedLinks;

    const createLinkMutation = useCreateClinicalAttachmentLink();
    const deleteLinkMutation = useDeleteClinicalAttachmentLink();

    const [selectedAttachmentForLink, setSelectedAttachmentForLink] = useState(null);
    const [selectedImageForLightbox, setSelectedImageForLightbox] = useState(null);
    const [imageMessages, setImageMessages] = useState({});
    const [retryGeneration, setRetryGeneration] = useState(0);
    const showImageStatus = async (file) => {
        try {
            const response = await getDriveImageStatus(file.file_path);
            setImageMessages((current) => ({ ...current, [file.id]: response.data.message || t('backup.image_unavailable') }));
        } catch {
            setImageMessages((current) => ({ ...current, [file.id]: t('backup.image_unavailable') }));
        }
    };

    const handleOpenLinkModal = (file, e) => {
        e?.stopPropagation();
        setSelectedAttachmentForLink(file);
    };

    const handleCreateLink = async (payload) => {
        if (onCreateAttachmentLink) {
            await onCreateAttachmentLink(payload);
        } else if (patientId) {
            await createLinkMutation.mutateAsync({ patientId, data: payload });
            refetchLinks();
        }
    };

    const handleDeleteLink = async (linkId) => {
        if (onDeleteAttachmentLink) {
            await onDeleteAttachmentLink(linkId);
        } else if (patientId) {
            await deleteLinkMutation.mutateAsync({ patientId, linkId });
            refetchLinks();
        }
    };

    const safeAttachments = Array.isArray(attachments) ? attachments : [];

    if (loading) {
        return (
            <div data-testid="patient-files-skeleton" className="space-y-5" aria-busy="true" aria-label={t('patientDetails.files.loading')}>
                <div className="h-16 animate-pulse rounded-card border border-border bg-surface-subtle" />
                <div className="grid grid-cols-2 gap-4 md:grid-cols-4 lg:grid-cols-5">
                    {Array.from({ length: 5 }).map((_, index) => (
                        <div key={index} className="overflow-hidden rounded-card border border-border bg-surface">
                            <div className="aspect-square animate-pulse bg-surface-subtle" />
                            <div className="space-y-2 p-2.5">
                                <div className="h-3 w-3/4 animate-pulse rounded bg-surface-subtle" />
                                <div className="h-3 w-1/2 animate-pulse rounded bg-surface-subtle" />
                            </div>
                        </div>
                    ))}
                </div>
            </div>
        );
    }

    if (isError) {
        return (
            <div className="space-y-3 rounded-card border border-rose-200 bg-rose-50/70 p-6 text-center dark:border-rose-900/50 dark:bg-rose-950/20" role="alert">
                <p className="text-sm font-bold text-rose-700 dark:text-rose-300">{t('patientDetails.files.load_error')}</p>
                <button
                    type="button"
                    onClick={() => reloadAttachments?.()}
                    className="inline-flex min-h-11 items-center justify-center gap-2 rounded-control bg-primary-700 px-4 py-2 text-sm font-bold text-white transition-colors hover:bg-primary-800"
                >
                    <RefreshCw size={16} aria-hidden="true" />
                    {t('patientDetails.files.retry')}
                </button>
            </div>
        );
    }

    return (
        <div className="space-y-5">
            <div className="flex justify-between items-center bg-surface p-4 rounded-card border border-border">
                <h3 className="font-semibold text-text-primary flex items-center gap-2">
                    <FileIcon size={18} className="text-text-muted" aria-hidden="true" />
                    {t('patientDetails.files.title')}
                </h3>
                <div className="flex items-center gap-2">
                    <button
                        type="button"
                        onClick={() => {
                            setRetryGeneration((prev) => prev + 1);
                            if (reloadAttachments) reloadAttachments();
                        }}
                        className="inline-flex h-10 w-10 items-center justify-center text-text-secondary hover:text-text-primary hover:bg-surface-hover rounded-control border border-border transition-colors"
                        title={t('patientDetails.files.refresh_tooltip')}
                        aria-label={t('patientDetails.files.refresh_tooltip')}
                    >
                        <RefreshCw size={16} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
                    </button>
                    <label className="inline-flex items-center gap-2 px-3.5 py-2 bg-primary-700 hover:bg-primary-800 text-white text-sm font-semibold rounded-control cursor-pointer transition-colors">
                        <Upload size={16} aria-hidden="true" />
                        {t('patientDetails.files.upload')}
                        <input
                            type="file"
                            className="hidden"
                            onChange={handleFileUpload}
                            accept=".jpg,.jpeg,.png,.webp,.bmp,.tiff,.tif,.pdf,.dcm,.doc,.docx,.xls,.xlsx"
                        />
                    </label>
                </div>
            </div>
            <p className="rounded-control border border-border bg-surface-subtle px-3 py-2 text-xs text-text-secondary">
                {t('patientDetails.files.upload_hint')}
            </p>

            <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 gap-4">
                {safeAttachments.map((file) => {
                    const linksForFile = (activeLinks || []).filter(
                        (l) => Number(l.attachment_id) === Number(file.id)
                    );
                    const isImage = file.file_type?.includes('image');
                    const isReady = !file.storage_status || file.storage_status === 'ready';
                    const isDeleting = file.storage_status === 'deleting';

                    return (
                        <div
                            key={file.id}
                            data-testid={`attachment-card-${file.id}`}
                            className="group flex flex-col overflow-hidden rounded-card border border-border bg-surface"
                        >
                            <div className="relative aspect-square bg-surface-subtle overflow-hidden">
                                {isImage ? (
                                    <ProtectedImage
                                        filePath={file.file_path}
                                        thumbnail
                                        storageStatus={file.storage_status}
                                        retryGeneration={retryGeneration}
                                        alt={file.filename}
                                        className="w-full h-full object-cover cursor-pointer"
                                        onClick={() => {
                                            if (!isReady) return;
                                            const primaryLink = linksForFile[0];
                                            setSelectedImageForLightbox({
                                                ...file,
                                                purpose_code: primaryLink?.purpose_code,
                                                tooth_key: primaryLink?.tooth_key,
                                                care_session_id: primaryLink?.care_session_id,
                                                work_item_id: primaryLink?.work_item_id,
                                                notes: primaryLink?.notes,
                                            });
                                        }}
                                    />
                                ) : (
                                    <div className="w-full h-full flex flex-col items-center justify-center text-text-muted p-4 text-center">
                                        <FileText size={32} className="mb-2" />
                                        <span dir="ltr" className="text-xs truncate w-full">{file.filename}</span>
                                    </div>
                                )}

                                {file.storage_status && file.storage_status !== 'ready' && <div className="absolute inset-x-0 top-0 z-10 bg-amber-50 p-2 text-xs text-amber-900" role="status">
                                    <span>
                                        {isPollingStalled && (file.storage_status === 'pending' || file.storage_status === 'deleting')
                                            ? t('backup.operation_delayed')
                                            : file.storage_status === 'pending'
                                            ? t('backup.image_pending')
                                            : file.storage_status === 'deleting'
                                            ? t('backup.image_deleting')
                                            : t('backup.image_unavailable')}
                                    </span>
                                    {isPollingStalled && (file.storage_status === 'pending' || file.storage_status === 'deleting') && reloadAttachments && (
                                        <button
                                            type="button"
                                            className="ms-2 underline font-medium text-amber-950 hover:text-black cursor-pointer"
                                            onClick={() => reloadAttachments()}
                                        >
                                            {t('backup.refresh_status')}
                                        </button>
                                    )}
                                    {file.storage_status === 'failed' && <button type="button" className="ms-2 underline" onClick={() => showImageStatus(file)}>{t('backup.image_details')}</button>}
                                    {imageMessages[file.id] && <p>{imageMessages[file.id]}</p>}
                                </div>}

                            </div>

                            {/* Clean Footer Strip (below radiograph — zero text or dark scrim overlaid on image) */}
                            <div className="border-t border-border bg-surface p-2.5 space-y-2">
                                <div className="flex items-center justify-between gap-2 text-xs">
                                    <span dir="ltr" className="truncate font-medium text-text-primary" title={file.filename}>{file.filename}</span>
                                    <span className="shrink-0 text-xs text-text-muted tabular-nums">
                                        {new Date(file.created_at).toLocaleDateString()}
                                    </span>
                                </div>
                                {linksForFile.length > 0 && (
                                    <div
                                        data-testid={`attachment-context-badges-${file.id}`}
                                        className="flex flex-wrap gap-1 tabular-nums"
                                    >
                                        {linksForFile.map((lnk) => (
                                            <div key={lnk.id} className="flex flex-wrap gap-1">
                                                {lnk.tooth_key && (
                                                    <span
                                                        data-testid={`badge-tooth-${lnk.tooth_key}`}
                                                        className="rounded border border-border bg-surface-subtle text-text-secondary px-1.5 py-0.5 text-xs font-medium"
                                                    >
                                                        T{lnk.tooth_key}
                                                    </span>
                                                )}
                                                {lnk.care_session_id && (
                                                    <span
                                                        data-testid={`badge-session-${lnk.care_session_id}`}
                                                        className="rounded border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-800 dark:text-emerald-300 px-1.5 py-0.5 text-xs font-medium"
                                                    >
                                                        S#{lnk.care_session_id}
                                                    </span>
                                                )}
                                                {lnk.purpose_code && (
                                                    <span
                                                        data-testid={`badge-purpose-${lnk.purpose_code}`}
                                                        className="rounded border border-primary-200 dark:border-primary-800/60 bg-primary-50 dark:bg-primary-950/40 text-primary-700 dark:text-primary-300 px-1.5 py-0.5 text-xs font-medium"
                                                    >
                                                        {getPurposeLabel(lnk.purpose_code, isArabic)}
                                                    </span>
                                                )}
                                            </div>
                                        ))}
                                    </div>
                                )}
                                <div className="flex items-center justify-end gap-1.5 border-t border-border/60 pt-2">
                                    {isImage && (
                                        <button
                                            type="button"
                                            disabled={!isReady}
                                            onClick={() => {
                                                if (!isReady) return;
                                                const primaryLink = linksForFile[0];
                                                setSelectedImageForLightbox({
                                                    ...file,
                                                    purpose_code: primaryLink?.purpose_code,
                                                    tooth_key: primaryLink?.tooth_key,
                                                    care_session_id: primaryLink?.care_session_id,
                                                    work_item_id: primaryLink?.work_item_id,
                                                    notes: primaryLink?.notes,
                                                });
                                            }}
                                            data-testid={`btn-preview-attachment-${file.id}`}
                                            aria-label={t('patientDetails.files.actions.preview', { name: file.filename })}
                                            title={t('patientDetails.files.actions.preview', { name: file.filename })}
                                            className="inline-flex h-10 w-10 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary hover:text-primary-700 dark:hover:text-primary-400 hover:bg-surface-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                                        >
                                            <Eye size={16} aria-hidden="true" />
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        onClick={(e) => handleOpenLinkModal(file, e)}
                                        data-testid={`btn-link-attachment-${file.id}`}
                                        aria-label={t('patientDetails.files.actions.link_context', { name: file.filename })}
                                        title={t('patientDetails.files.actions.link_context', { name: file.filename })}
                                        className="inline-flex h-10 w-10 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary hover:text-primary-700 dark:hover:text-primary-400 hover:bg-surface-hover transition-colors"
                                    >
                                        <Link2 size={16} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        disabled={!isReady}
                                        onClick={() => {
                                            if (!isReady) return;
                                            window.open(buildAttachmentUrl(file.file_path), '_blank', 'noopener,noreferrer');
                                        }}
                                        aria-label={t('patientDetails.files.actions.open', { name: file.filename })}
                                        title={t('patientDetails.files.actions.open', { name: file.filename })}
                                        className="inline-flex h-10 w-10 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary hover:text-primary-700 dark:hover:text-primary-400 hover:bg-surface-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                                    >
                                        <ExternalLink size={16} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        disabled={isDeleting}
                                        onClick={() => handleDeleteAttachment(file.id)}
                                        aria-label={t('patientDetails.files.actions.delete', { name: file.filename })}
                                        title={t('patientDetails.files.actions.delete', { name: file.filename })}
                                        className="inline-flex h-10 w-10 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary hover:text-rose-700 dark:hover:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/30 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                                    >
                                        <Trash2 size={16} aria-hidden="true" />
                                    </button>
                                </div>
                            </div>
                        </div>
                    );
                })}

                {safeAttachments.length === 0 && (
                    <div className="col-span-full py-12 text-center text-text-secondary bg-surface-subtle/50 border border-dashed border-border rounded-card">
                        <Upload size={36} className="mx-auto mb-3 text-text-muted opacity-40" />
                        <p className="text-sm">{t('patientDetails.files.empty')}</p>
                    </div>
                )}
            </div>

            {/* Context Linking Modal */}
            {selectedAttachmentForLink && (
                <LinkClinicalAttachmentModal
                    isOpen={Boolean(selectedAttachmentForLink)}
                    onClose={() => setSelectedAttachmentForLink(null)}
                    attachment={selectedAttachmentForLink}
                    patientId={patientId}
                    patient={patient}
                    activeCareSession={activeCareSession}
                    workItems={workItems}
                    existingLinks={activeLinks}
                    onLinkCreated={handleCreateLink}
                    onLinkDeleted={handleDeleteLink}
                    isArabic={isArabic}
                />
            )}

            {/* Full Image Preview Lightbox */}
            {selectedImageForLightbox && (
                <DiagnosticImageLightbox
                    isOpen={Boolean(selectedImageForLightbox)}
                    onClose={() => setSelectedImageForLightbox(null)}
                    image={selectedImageForLightbox}
                    isArabic={isArabic}
                />
            )}
        </div>
    );
};

PatientFiles.propTypes = {
    attachments: PropTypes.array,
    handleFileUpload: PropTypes.func,
    handleDeleteAttachment: PropTypes.func,
    loading: PropTypes.bool,
    reloadAttachments: PropTypes.func,
    isError: PropTypes.bool,
    isPollingStalled: PropTypes.bool,
    patientId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
    patient: PropTypes.object,
    activeCareSession: PropTypes.object,
    workItems: PropTypes.array,
    attachmentLinks: PropTypes.array,
    onCreateAttachmentLink: PropTypes.func,
    onDeleteAttachmentLink: PropTypes.func,
};

export default PatientFiles;
