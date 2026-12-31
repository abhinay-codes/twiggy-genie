import { Suspense } from "react";
import { redirect } from "next/navigation";

import { LoginForm } from "@/components/auth/login-form";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/spinner";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function LoginPage() {
  const session = await readServerSession();
  if (session && session.tokenScope === "api") {
    redirect("/profile");
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16 lg:px-8">
      <Suspense
        fallback={
          <Card className="mx-auto w-full max-w-md space-y-4 p-8">
            <Skeleton className="h-8 w-40" />
            <Skeleton className="h-11 w-full" />
            <Skeleton className="h-11 w-full" />
            <Skeleton className="h-12 w-full" />
          </Card>
        }
      >
        <LoginForm />
      </Suspense>
    </div>
  );
}
