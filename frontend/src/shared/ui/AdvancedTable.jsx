import { useRef, useState } from 'react';
import {
    useReactTable,
    getCoreRowModel,
    getSortedRowModel,
    getFilteredRowModel,
    getPaginationRowModel,
    flexRender,
} from '@tanstack/react-table';
import { useVirtualizer } from '@tanstack/react-virtual';
import { ChevronUp, ChevronDown, ChevronsUpDown, Search, LayoutGrid } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const VirtualizedBody = ({ rows, containerRef, onRowClick }) => {
    const rowVirtualizer = useVirtualizer({
        count: rows.length,
        getScrollElement: () => containerRef.current,
        estimateSize: () => 56,
        overscan: 10,
    });

    const virtualRows = rowVirtualizer.getVirtualItems();
    const totalSize = rowVirtualizer.getTotalSize();
    const paddingTop = virtualRows.length > 0 ? virtualRows[0]?.start || 0 : 0;
    const paddingBottom = virtualRows.length > 0
        ? totalSize - (virtualRows[virtualRows.length - 1]?.end || 0)
        : 0;

    return (
        <>
            {paddingTop > 0 && <tr><td style={{ height: `${paddingTop}px` }} /></tr>}
            {virtualRows.map((virtualRow) => {
                const row = rows[virtualRow.index];
                return (
                    <tr
                        key={row.id}
                        onClick={() => onRowClick?.(row.original)}
                        className={`relative border-b border-border/60 transition-colors duration-fast last:border-0 hover:bg-surface-subtle ${onRowClick ? 'cursor-pointer' : ''}`}
                    >
                        {row.getVisibleCells().map((cell) => (
                            <td key={cell.id} className="p-4 text-sm text-text-primary tabular-nums">
                                {flexRender(cell.column.columnDef.cell, cell.getContext())}
                            </td>
                        ))}
                    </tr>
                );
            })}
            {paddingBottom > 0 && <tr><td style={{ height: `${paddingBottom}px` }} /></tr>}
        </>
    );
};

const StandardBody = ({ rows, onRowClick }) => (
    <>
        {rows.map((row) => (
            <tr
                key={row.id}
                onClick={() => onRowClick?.(row.original)}
                className={`relative border-b border-border/60 transition-colors duration-fast last:border-0 hover:bg-surface-subtle ${onRowClick ? 'cursor-pointer' : ''}`}
            >
                {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className="p-4 text-sm text-text-primary tabular-nums">
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                ))}
            </tr>
        ))}
    </>
);

const AdvancedTable = ({
    data = [],
    columns = [],
    isLoading = false,
    emptyMessage,
    onRowClick,
    enableVirtualization = false,
    pagination = true,
    pageSize = 10,
    className = '',
    title,
    actions,
    mobileCards = true,
}) => {
    const { t } = useTranslation();
    const [sorting, setSorting] = useState([]);
    const [globalFilter, setGlobalFilter] = useState('');
    const [columnVisibility, setColumnVisibility] = useState({});

    const table = useReactTable({
        data,
        columns,
        state: { sorting, globalFilter, columnVisibility },
        onSortingChange: setSorting,
        onGlobalFilterChange: setGlobalFilter,
        onColumnVisibilityChange: setColumnVisibility,
        getCoreRowModel: getCoreRowModel(),
        getSortedRowModel: getSortedRowModel(),
        getFilteredRowModel: getFilteredRowModel(),
        getPaginationRowModel: pagination ? getPaginationRowModel() : undefined,
        initialState: { pagination: { pageSize } },
    });

    const { rows } = table.getRowModel();
    const tableContainerRef = useRef(null);

    const renderMobileHeader = (cell) => {
        const header = table.getFlatHeaders().find(item => item.column.id === cell.column.id);
        if (!header) return cell.column.id;
        return flexRender(header.column.columnDef.header, header.getContext());
    };

    return (
        <div className={`flex min-w-0 flex-col gap-4 ${className}`}>
            <div className="flex min-w-0 flex-col gap-3 md:flex-row md:items-center md:justify-between md:gap-4">
                {title && (
                    <h3 className="min-w-0 break-words text-lg font-bold tracking-tight text-text-primary">
                        {title}
                    </h3>
                )}
                <div className="flex min-w-0 flex-1 flex-col gap-2 sm:flex-row sm:items-center md:max-w-md">
                    <div className="relative min-w-0 flex-1">
                        <Search className="pointer-events-none absolute end-3 top-1/2 -translate-y-1/2 text-text-muted" size={18} aria-hidden="true" />
                        <input
                            type="search"
                            value={globalFilter ?? ''}
                            onChange={(event) => setGlobalFilter(event.target.value)}
                            placeholder={t('common.search', 'Search...')}
                            className="min-h-11 w-full rounded-control border border-border bg-input py-2 ps-3 pe-10 text-sm text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20 sm:ps-4"
                        />
                    </div>
                    {actions && <div className="flex min-w-0 flex-wrap items-center gap-2 [&>*]:min-h-11">{actions}</div>}
                </div>
            </div>

            {mobileCards && (
                <div className="grid gap-3 md:hidden">
                    {isLoading ? (
                        Array.from({ length: 4 }).map((_, index) => (
                            <div key={index} className="rounded-card border border-border bg-surface p-3 animate-pulse">
                                <div className="mb-3 h-4 w-1/2 rounded-full bg-surface-subtle" />
                                <div className="space-y-2">
                                    <div className="h-10 rounded-control bg-surface-subtle" />
                                    <div className="h-10 rounded-control bg-surface-subtle" />
                                </div>
                            </div>
                        ))
                    ) : rows.length > 0 ? (
                        rows.map((row) => (
                            <article
                                key={row.id}
                                onClick={() => onRowClick?.(row.original)}
                                onKeyDown={(event) => {
                                    if (onRowClick && (event.key === 'Enter' || event.key === ' ')) {
                                        event.preventDefault();
                                        onRowClick(row.original);
                                    }
                                }}
                                role={onRowClick ? 'button' : undefined}
                                tabIndex={onRowClick ? 0 : undefined}
                                className={`min-w-0 rounded-card border border-border bg-surface p-3 sm:p-4 ${onRowClick ? 'cursor-pointer focus-visible:ring-focus' : ''}`}
                            >
                                <dl className="divide-y divide-border/70">
                                    {row.getVisibleCells().map((cell) => (
                                        <div key={cell.id} className="grid min-w-0 grid-cols-[minmax(5.5rem,0.8fr)_minmax(0,1.2fr)] items-start gap-2 py-2.5 first:pt-0 last:pb-0">
                                            <dt className="min-w-0 break-words text-xs font-semibold text-text-muted">
                                                {renderMobileHeader(cell)}
                                            </dt>
                                            <dd className="min-w-0 break-words text-end text-sm text-text-primary tabular-nums [&_button]:min-h-11 [&_a]:min-h-11 [&_select]:min-h-11">
                                                {flexRender(cell.column.columnDef.cell, cell.getContext())}
                                            </dd>
                                        </div>
                                    ))}
                                </dl>
                            </article>
                        ))
                    ) : (
                        <div className="rounded-card border border-border bg-surface p-8 text-center">
                            <div className="mx-auto mb-3 inline-flex h-12 w-12 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-muted">
                                <LayoutGrid size={24} aria-hidden="true" />
                            </div>
                            <p className="font-semibold text-text-secondary">{emptyMessage || t('common.no_data', 'No data available')}</p>
                        </div>
                    )}
                </div>
            )}

            <div className={`${mobileCards ? 'hidden md:flex' : 'flex'} min-w-0 flex-col overflow-hidden rounded-card border border-border bg-surface`}>
                <div
                    ref={tableContainerRef}
                    className={`relative overflow-x-auto overscroll-x-contain ${enableVirtualization ? 'max-h-[600px] overflow-y-auto' : ''}`}
                >
                    <table className="w-full min-w-max border-collapse text-start tabular-nums">
                        <thead className="sticky top-0 z-sticky border-b border-border bg-surface-subtle">
                            {table.getHeaderGroups().map((headerGroup) => (
                                <tr key={headerGroup.id}>
                                    {headerGroup.headers.map((header) => (
                                        <th
                                            key={header.id}
                                            className="select-none px-4 py-3 text-start text-xs font-semibold text-text-secondary"
                                        >
                                            <button
                                                type="button"
                                                onClick={header.column.getCanSort() ? header.column.getToggleSortingHandler() : undefined}
                                                disabled={!header.column.getCanSort()}
                                                className={`flex min-h-11 items-center gap-2 rounded-control text-start ${header.column.getCanSort() ? 'cursor-pointer transition-colors hover:text-primary' : 'cursor-default'}`}
                                            >
                                                {flexRender(header.column.columnDef.header, header.getContext())}
                                                {header.column.getCanSort() && (
                                                    <span className="text-text-muted" aria-hidden="true">
                                                        {{ asc: <ChevronUp size={14} />, desc: <ChevronDown size={14} /> }[header.column.getIsSorted()] ?? <ChevronsUpDown size={14} opacity={0.35} />}
                                                    </span>
                                                )}
                                            </button>
                                        </th>
                                    ))}
                                </tr>
                            ))}
                        </thead>
                        <tbody>
                            {isLoading ? (
                                Array.from({ length: 5 }).map((_, index) => (
                                    <tr key={index} className="border-b border-border/50 animate-pulse">
                                        {columns.map((_, columnIndex) => (
                                            <td key={columnIndex} className="p-4">
                                                <div className="h-4 w-full rounded-full bg-surface-subtle" />
                                            </td>
                                        ))}
                                    </tr>
                                ))
                            ) : enableVirtualization ? (
                                <VirtualizedBody rows={rows} containerRef={tableContainerRef} onRowClick={onRowClick} />
                            ) : (
                                <StandardBody rows={rows} onRowClick={onRowClick} />
                            )}
                        </tbody>
                    </table>

                    {!isLoading && rows.length === 0 && (
                        <div className="p-12 text-center">
                            <div className="mb-4 inline-flex h-12 w-12 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-muted">
                                <LayoutGrid size={24} aria-hidden="true" />
                            </div>
                            <p className="font-semibold text-text-secondary">{emptyMessage || t('common.no_data', 'No data available')}</p>
                        </div>
                    )}
                </div>

                {pagination && rows.length > 0 && (
                    <div className="hidden md:flex min-w-0 items-center justify-between gap-3 border-t border-border bg-surface-subtle px-4 py-3">
                        <span className="text-xs font-semibold text-text-secondary tabular-nums">
                            {t('common.page', 'Page')} {table.getState().pagination.pageIndex + 1} {t('common.of', 'of')} {table.getPageCount()}
                        </span>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                onClick={() => table.previousPage()}
                                disabled={!table.getCanPreviousPage()}
                                className="min-h-11 rounded-control border border-border bg-surface px-3 py-2 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {t('common.previous', 'Prev')}
                            </button>
                            <button
                                type="button"
                                onClick={() => table.nextPage()}
                                disabled={!table.getCanNextPage()}
                                className="min-h-11 rounded-control border border-border bg-surface px-3 py-2 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {t('common.next', 'Next')}
                            </button>
                        </div>
                    </div>
                )}
            </div>

            {mobileCards && pagination && rows.length > 0 && (
                <div className="flex md:hidden min-w-0 flex-col gap-3 rounded-card border border-border bg-surface-subtle p-3">
                    <span className="text-center text-xs font-semibold text-text-secondary tabular-nums">
                        {t('common.page', 'Page')} {table.getState().pagination.pageIndex + 1} {t('common.of', 'of')} {table.getPageCount()}
                    </span>
                    <div className="grid grid-cols-2 gap-2">
                        <button
                            type="button"
                            onClick={() => table.previousPage()}
                            disabled={!table.getCanPreviousPage()}
                            className="min-h-11 rounded-control border border-border bg-surface px-3 py-2 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {t('common.previous', 'Prev')}
                        </button>
                        <button
                            type="button"
                            onClick={() => table.nextPage()}
                            disabled={!table.getCanNextPage()}
                            className="min-h-11 rounded-control border border-border bg-surface px-3 py-2 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {t('common.next', 'Next')}
                        </button>
                    </div>
                </div>
            )}
        </div>
    );
};

export default AdvancedTable;
