import { redirect } from "next/navigation";

import { ChatWorkspace } from "@/components/chat/chat-workspace";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function ChatPage() {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    redirect("/login?next=/chat");
  }

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-8 lg:px-8">
      <ChatWorkspace />
    </div>
  );
}
