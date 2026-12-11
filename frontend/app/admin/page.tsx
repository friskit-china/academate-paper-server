import type { Metadata } from "next";

import { AdminConsole } from "./admin-console";

export const metadata: Metadata = { title: "后台管理" };

export default function AdminPage() {
  return <AdminConsole />;
}
