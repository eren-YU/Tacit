import type { ReactNode } from "react";
import type { KnowledgeItem } from "../../types/api";
import { KnowledgeCard } from "../../components/domain";
import { Button, EmptyState, ErrorState, Skeleton } from "../../components/ui";
import { t } from "../../copy";

export interface KnowledgeListProps {
  items: KnowledgeItem[];
  selectedId?: string;
  loading?: boolean;
  loadingMore?: boolean;
  error?: Error | null;
  hasMore?: boolean;
  emptyTitle: string;
  emptyReason?: string;
  emptyAction?: ReactNode;
  onSelect: (item: KnowledgeItem) => void;
  onLoadMore?: () => void;
  onRetry?: () => void;
  renderActions?: (item: KnowledgeItem) => ReactNode;
}

export function KnowledgeList({
  items,
  selectedId,
  loading = false,
  loadingMore = false,
  error = null,
  hasMore = false,
  emptyTitle,
  emptyReason,
  emptyAction,
  onSelect,
  onLoadMore,
  onRetry,
  renderActions,
}: KnowledgeListProps) {
  if (loading && items.length === 0) {
    return (
      <div className="mem-list" aria-live="polite">
        <Skeleton height={116} radius={16} delayMs={150} label={t("common.loading")} />
        <Skeleton height={116} radius={16} delayMs={150} label={t("common.loading")} />
        <Skeleton height={116} radius={16} delayMs={150} label={t("common.loading")} />
      </div>
    );
  }

  if (error && items.length === 0) {
    return (
      <ErrorState
        message={error.message || t("common.error")}
        onRetry={onRetry}
        retryLabel={t("common.retry")}
      />
    );
  }

  if (items.length === 0) {
    return (
      <EmptyState
        title={emptyTitle}
        reason={emptyReason}
        action={emptyAction}
      />
    );
  }

  return (
    <div className="mem-list">
      {items.map((item) => (
        <KnowledgeCard
          key={item.item_id}
          item={item}
          focused={selectedId === item.item_id}
          onSelect={onSelect}
          actions={renderActions?.(item)}
        />
      ))}

      {hasMore && onLoadMore && (
        <div className="mem-list-more">
          <Button
            variant="secondary"
            size="sm"
            loading={loadingMore}
            onClick={onLoadMore}
          >
            加载更多
          </Button>
        </div>
      )}
    </div>
  );
}
