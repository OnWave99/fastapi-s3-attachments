import { expect, test } from "@playwright/test"
import { createUser } from "./utils/privateApi"
import { randomEmail, randomItemTitle, randomPassword } from "./utils/random"
import { logInUser } from "./utils/user"

const SAMPLE_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAI0lEQVR4nGNUTX7NQApgIkk1w6gG4gATkergYFQDMYDkUAIAoNABk2INf6cAAAAASUVORK5CYII=",
  "base64",
)

const SAMPLE_PDF = Buffer.from(
  "%PDF-1.4\n" +
    "1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n" +
    "2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n" +
    "3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 10 10]>>endobj\n" +
    "trailer<</Root 1 0 R>>\n" +
    "%%EOF\n",
)

const FAKE_PNG = Buffer.from("\x7fELF\x02\x01\x01\x00not-a-real-png-image")

test.describe("Item attachments", () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  let email: string
  const password = randomPassword()

  test.beforeAll(async () => {
    email = randomEmail()
    await createUser({ email, password })
  })

  test.beforeEach(async ({ page }) => {
    await logInUser(page, email, password)
    await page.goto("/items")
  })

  test("Upload image and PDF, preview thumbnail, download, reject invalid file, and delete", async ({
    page,
    request,
  }) => {
    const itemTitle = randomItemTitle()

    await page.getByRole("button", { name: "Add Item" }).click()
    await page.getByLabel("Title").fill(itemTitle)
    await page.getByRole("button", { name: "Save" }).click()
    await expect(page.getByText("Item created successfully")).toBeVisible()
    await expect(page.getByRole("dialog")).not.toBeVisible()

    const itemRow = page.getByRole("row").filter({ hasText: itemTitle })
    await itemRow.getByRole("button", { name: "Attachments" }).click()

    const dialog = page.getByRole("dialog")
    await expect(dialog.getByText("No attachments yet")).toBeVisible()
    await expect(dialog.getByText("0 / 20")).toBeVisible()

    const fileInput = dialog.locator('input[type="file"]')

    // Upload a valid PNG directly to MinIO and verify the generated WebP thumbnail loads.
    await fileInput.setInputFiles({
      name: "photo.png",
      mimeType: "image/png",
      buffer: SAMPLE_PNG,
    })

    await expect(page.getByText("Attachment uploaded successfully")).toBeVisible()
    await expect(dialog.getByText("photo.png")).toBeVisible()
    await expect(dialog.getByText("1 / 20")).toBeVisible()

    const thumb = dialog.locator('img[alt="photo.png"]')
    await expect(thumb).toBeVisible()
    await expect
      .poll(() =>
        thumb.evaluate(
          (img: HTMLImageElement) => img.complete && img.naturalWidth > 0,
        ),
      )
      .toBe(true)

    // Upload a valid PDF and verify the signed download link returns the original bytes.
    await fileInput.setInputFiles({
      name: "report.pdf",
      mimeType: "application/pdf",
      buffer: SAMPLE_PDF,
    })

    await expect(dialog.getByText("report.pdf")).toBeVisible()
    await expect(dialog.getByText("2 / 20")).toBeVisible()

    const downloadHref = await dialog
      .getByRole("link", { name: "Download report.pdf" })
      .getAttribute("href")
    expect(downloadHref).toBeTruthy()
    const downloaded = await request.get(downloadHref!)
    expect(downloaded.status()).toBe(200)
    expect(await downloaded.body()).toEqual(SAMPLE_PDF)

    // Upload an executable disguised as PNG: backend rejects it and user stays logged in.
    await fileInput.setInputFiles({
      name: "disguised.png",
      mimeType: "image/png",
      buffer: FAKE_PNG,
    })

    await expect(page.getByText("file type not allowed")).toBeVisible()
    await expect(dialog).toBeVisible()
    await expect(dialog.getByText("disguised.png")).not.toBeVisible()
    await expect(dialog.getByText("2 / 20")).toBeVisible()

    // Delete the PNG attachment and verify the list updates.
    await dialog.getByRole("button", { name: "Delete photo.png" }).click()
    await expect(page.getByText("Attachment deleted successfully")).toBeVisible()
    await expect(dialog.getByText("photo.png")).not.toBeVisible()
    await expect(dialog.getByText("1 / 20")).toBeVisible()
  })
})
