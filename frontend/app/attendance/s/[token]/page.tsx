import { CheckPage } from "../../CheckPage";

export default function Page({ params }: { params: { token: string } }) {
  return <CheckPage key={params.token} token={params.token} />;
}
