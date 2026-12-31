import { redirect } from "next/navigation";

import { ProfileWorkspace } from "@/components/profile/profile-workspace";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function ProfilePage() {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    redirect("/login?next=/profile");
  }

  return (
    <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div className="mb-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-coral">
          Account
        </p>
        <h1 className="mt-1 font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
          Your profile &amp; security
        </h1>
        <p className="mt-1.5 text-sm text-muted sm:text-base">
          Keep your dietary rules, allergen exclusions, delivery details, and
          password up to date.
        </p>
      </div>
      <ProfileWorkspace />
    </div>
  );
}
