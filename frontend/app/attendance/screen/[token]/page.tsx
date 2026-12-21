import { OfficeScreen } from "../../OfficeScreen";

export default function Page({ params }: { params: { token: string } }) {
  return <OfficeScreen key={params.token} token={params.token} />;
}
