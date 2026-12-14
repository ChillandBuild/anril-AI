import { redirect } from "next/navigation";
import { DEVELOPER_HOME } from "../nav";

export default function DeveloperIndex() {
  redirect(DEVELOPER_HOME);
}
