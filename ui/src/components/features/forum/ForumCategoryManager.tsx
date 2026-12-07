"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";

import { getListForumCategoriesQueryKey, useDeleteForumCategory } from "@/client/forum/forum";

import type { ForumCategoryDefinition } from "./categories";
import { ForumCategoryForm } from "./ForumCategoryForm";

/** Owner-only panel for creating and archiving forum categories. */
export function ForumCategoryManager({
  categories,
  hidden,
  onCategoryArchived,
}: {
  categories: ForumCategoryDefinition[];
  hidden: boolean;
  onCategoryArchived: (categoryId: string) => void;
}) {
  const queryClient = useQueryClient();
  const deleteCategoryMutation = useDeleteForumCategory();
  const invalidateCategories = () => {
    queryClient.invalidateQueries({
      queryKey: getListForumCategoriesQueryKey(),
    });
  };

  return (
    <div className="card bg-base-200 shadow-sm mb-4" hidden={hidden}>
      <div className="card-body">
        <div className="flex items-center justify-between gap-3">
          <h2 className="card-title">Forum Categories</h2>
          <span className="text-xs text-base-content/50">
            Deleting archives the category and keeps existing threads readable.
          </span>
        </div>
        <ForumCategoryForm />
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {categories.map((item) => {
            const Icon = item.icon;
            return (
              <div
                key={item.id}
                className="flex items-center justify-between gap-2 rounded-lg border border-base-300 px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <Icon className="h-4 w-4 text-base-content/60" />
                    <span className="truncate text-sm font-medium">{item.label}</span>
                    <span className={`badge badge-xs ${item.badgeClass}`}>{item.id}</span>
                  </div>
                  <p className="truncate text-xs text-base-content/50">{item.description}</p>
                </div>
                <button
                  className="btn btn-ghost btn-xs text-error"
                  onClick={() =>
                    deleteCategoryMutation.mutate(
                      { categoryKey: item.id },
                      {
                        onSuccess: () => {
                          onCategoryArchived(item.id);
                          invalidateCategories();
                        },
                      },
                    )
                  }
                  disabled={deleteCategoryMutation.isPending}
                  title="Archive category"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
