// Test-only values. Nothing here is a real credential and none of it works outside this offline harness.
export const JWT_SECRET = "e2e-test-only-jwt-secret-not-used-anywhere-else";
export const PASSWORD = "e2e-only-Passw0rd!";
export const TENANT_A = "aaaaaaaa-0000-4000-8000-000000000001";
export const TENANT_B = "bbbbbbbb-0000-4000-8000-000000000002";
export const USERS = [
  { id: "11111111-0000-4000-8000-000000000001", email: "admin@e2e.test", password: PASSWORD },
  { id: "22222222-0000-4000-8000-000000000002", email: "owner-a@e2e.test", password: PASSWORD },
  { id: "33333333-0000-4000-8000-000000000003", email: "owner-b@e2e.test", password: PASSWORD },
];
