import { test as base, expect } from '@playwright/test'

const method = (dotted) => `/api/method/${dotted}`

// The test-only backend endpoints need a System Manager session. CI creates the site with
// --admin-password admin; set E2E_ADMIN_PASSWORD when your site uses another password.
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD || 'admin'

export const test = base.extend({
  backend: async ({ playwright, baseURL }, use) => {
    const backend = await playwright.request.newContext({ baseURL })
    const res = await backend.post(method('login'), { form: { usr: 'Administrator', pwd: ADMIN_PASSWORD } })
    expect(res.ok(), `Administrator login failed: ${res.status()}`).toBeTruthy()
    await use(backend)
    await backend.dispose()
  },

  teams: async ({ page, backend, users }, use) => {
    const api = (endpoint) => method(`central.api.teams.${endpoint}`)

    const addMember = async ({ owner, role = 'Developer' }) => {
      const member = await users.seed()

      const invite = await page.request.post(api('invite_team_member'), {
        form: { team: owner.team, email: member.email, role },
      })
      expect(invite.ok(), `invite_team_member failed: ${invite.status()} ${await invite.text()}`).toBeTruthy()
      const invitation = (await invite.json()).message

      await users.login(member)
      const accept = await page.request.post(api('accept_invitation'), { form: { invitation } })
      expect(accept.ok(), `accept_invitation failed: ${accept.status()} ${await accept.text()}`).toBeTruthy()
      await users.login(owner)

      return member
    }

    const setTrustTier = async ({ team, maxSpend = 50000 }) => {
      const res = await backend.post(method('central.billing.tests.e2e.set_trust_tier'), {
        form: { team, max_spend: maxSpend },
      })
      expect(res.ok(), `set_trust_tier failed: ${res.status()}`).toBeTruthy()
      return (await res.json()).message
    }

    await use({ addMember, setTrustTier })
  },

  users: async ({ page, backend }, use) => {
    const seeded = []

    const seed = async ({ scenario = 'profile_pending', currency = 'INR' } = {}) => {
      let creds

      await expect(async () => {
        const res = await backend.post(method('central.billing.tests.e2e.seed'), {
          form: { scenario, currency },
        })
        expect(res.ok(), `seed failed: ${res.status()} ${await res.text()}`).toBeTruthy()
        creds = (await res.json()).message
      }).toPass({ timeout: 5_000 })

      seeded.push(creds)
      return creds
    }

    const login = async ({ email, password }) => {
      const res = await page.request.post(method('login'), { form: { usr: email, pwd: password } })
      expect(res.ok(), `login failed: ${res.status()}`).toBeTruthy()
    }

    const signIn = async (options) => {
      const creds = await seed(options)
      await login(creds)
      return creds
    }

    const reopenOnboarding = async ({ team }) => {
      const res = await backend.post(method('central.billing.tests.e2e.reopen_onboarding'), { form: { team } })
      expect(res.ok(), `reopen_onboarding failed: ${res.status()} ${await res.text()}`).toBeTruthy()
    }

    await use({ seed, login, signIn, reopenOnboarding })

    for (const creds of seeded) {
      await backend
        .post(method('central.billing.tests.e2e.teardown'), { form: { team: creds.team, email: creds.email } })
        .catch(() => {})
    }
  },
})
