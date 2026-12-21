import { LeaveForm } from "../../LeaveForm";

export default function Page({ params }: { params: { token: string } }) {
  return <LeaveForm key={params.token} token={params.token} />;
}
