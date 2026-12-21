import type { Changes } from "../context";
import type { Option } from "../forms";

export interface Login {
  id: number;
  name: string;
  role: string;
  role_name: string;
  branch_id: number | null;
  /** "All"; "?" = a branch manager without one. */
  office: string;
  phone: string;
  phone_text: string;
  signs_in: boolean;
  active: boolean;
  you: boolean;
  staff_id: number | null;
  own_staff: string;
  by_number: boolean;
  can_role: boolean;
  can_switch: boolean;
}

export interface LoginsData {
  users: Login[];
  team: { anril_user_id: string; name: string; role: string }[];
  roles: Option[];
  offices: Option[];
  staff: Option[];
}

export interface FormProps extends Changes {
  data: LoginsData;
  onClose: () => void;
}
