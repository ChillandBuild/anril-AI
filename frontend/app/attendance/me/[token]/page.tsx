import { Dashboard } from "../../Dashboard";

export default function Page({ params }: { params: { token: string } }) {
  return <Dashboard key={params.token} token={params.token} />;
}
