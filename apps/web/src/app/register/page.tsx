import { redirect } from "next/navigation";

import { RegisterForm } from "@/components/auth/register-form";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function RegisterPage() {
  const session = await readServerSession();
  if (session && session.tokenScope === "api") {
    redirect("/profile");
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16 lg:px-8">
      <RegisterForm />
    </div>
  );
}
