import { createFileRoute, redirect } from "@tanstack/react-router";

/** Legacy `/forum/posts/{id}` links go to the post page at `/forum/{id}`. */
export const Route = createFileRoute("/_auth/forum/posts/$postId")({
  beforeLoad: ({ params }) => {
    throw redirect({ to: "/forum/$postId", params: { postId: params.postId }, replace: true });
  },
});
