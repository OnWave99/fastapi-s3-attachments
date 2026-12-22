import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import {
  Download,
  FileText,
  Loader2,
  Paperclip,
  Trash2,
  Upload,
} from "lucide-react"
import { type ChangeEvent, type DragEvent, useId, useState } from "react"

import {
  type AttachmentListItem,
  AttachmentsService,
  type ItemPublic,
} from "@/client"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import useCustomToast from "@/hooks/useCustomToast"
import { cn } from "@/lib/utils"
import { handleError } from "@/utils"

const MAX_BYTES = 10 * 1024 * 1024
const MAX_PER_ITEM = 20
const ACCEPTED_TYPES =
  "image/jpeg,image/png,image/webp,image/gif,application/pdf"

const EXTENSION_MIME: Record<string, string> = {
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".pdf": "application/pdf",
}

type UploadStage = "idle" | "preparing" | "uploading" | "processing"

function resolveContentType(file: File): string {
  if (file.type) {
    return file.type
  }
  const dot = file.name.lastIndexOf(".")
  if (dot !== -1) {
    const ext = file.name.slice(dot).toLowerCase()
    if (ext in EXTENSION_MIME) {
      return EXTENSION_MIME[ext]
    }
  }
  return "application/octet-stream"
}

function formatBytes(bytes: number | null): string {
  if (bytes === null) {
    return "-"
  }
  if (bytes < 1024) {
    return `${bytes} B`
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function formatContentType(contentType: string | null): string {
  if (!contentType) {
    return "FILE"
  }
  const subtype = contentType.split("/")[1]
  return subtype ? subtype.toUpperCase() : contentType.toUpperCase()
}

function uploadToPresignedPost(
  url: string,
  fields: Record<string, string>,
  file: File,
  onProgress: (percent: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const formData = new FormData()
    for (const [key, value] of Object.entries(fields)) {
      formData.append(key, value)
    }
    formData.append("file", file)

    const xhr = new XMLHttpRequest()
    xhr.open("POST", url)
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.round((event.loaded / event.total) * 100))
      }
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress(100)
        resolve()
      } else {
        reject(new Error(`Storage rejected the upload (HTTP ${xhr.status})`))
      }
    }
    xhr.onerror = () => {
      reject(new Error("Network error while uploading to storage"))
    }
    xhr.send(formData)
  })
}

interface AttachmentRowProps {
  attachment: AttachmentListItem
  isDeleting: boolean
  onDelete: (attachmentId: string) => void
}

function AttachmentRow({
  attachment,
  isDeleting,
  onDelete,
}: AttachmentRowProps) {
  return (
    <div className="flex items-center gap-3 rounded-lg border p-2.5">
      {attachment.thumbnail_url ? (
        <img
          src={attachment.thumbnail_url}
          alt={attachment.filename}
          className="size-12 shrink-0 rounded border object-cover"
        />
      ) : (
        <div className="flex size-12 shrink-0 items-center justify-center rounded border bg-muted text-muted-foreground">
          <FileText className="size-5" />
        </div>
      )}

      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium" title={attachment.filename}>
          {attachment.filename}
        </p>
        <div className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
          <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
            {formatContentType(attachment.content_type)}
          </Badge>
          <span>{formatBytes(attachment.size)}</span>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1">
        <Button variant="ghost" size="icon" asChild>
          <a
            href={attachment.download_url}
            download={attachment.filename}
            target="_blank"
            rel="noreferrer"
            aria-label={`Download ${attachment.filename}`}
          >
            <Download className="size-4" />
          </a>
        </Button>
        <Button
          variant="ghost"
          size="icon"
          disabled={isDeleting}
          aria-label={`Delete ${attachment.filename}`}
          onClick={() => onDelete(attachment.id)}
        >
          {isDeleting ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Trash2 className="size-4 text-destructive" />
          )}
        </Button>
      </div>
    </div>
  )
}

interface ItemAttachmentsProps {
  item: ItemPublic
}

export function ItemAttachments({ item }: ItemAttachmentsProps) {
  const inputId = useId()
  const [isOpen, setIsOpen] = useState(false)
  const [isDragging, setIsDragging] = useState(false)
  const [stage, setStage] = useState<UploadStage>("idle")
  const [progress, setProgress] = useState(0)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const queryClient = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()

  const queryKey = ["items", item.id, "attachments"] as const

  const { data, isLoading } = useQuery({
    queryKey,
    queryFn: async () =>
      (await AttachmentsService.listAttachments({ path: { id: item.id } }))
        .data,
    enabled: isOpen,
  })

  const uploadMutation = useMutation({
    mutationFn: async (file: File) => {
      if (file.size === 0) {
        throw new Error("File is empty")
      }
      if (file.size > MAX_BYTES) {
        throw new Error("File exceeds the 10 MB limit")
      }

      setStage("preparing")
      setProgress(0)
      const contentType = resolveContentType(file)
      const { data: presigned } =
        await AttachmentsService.createAttachmentUpload({
          path: { id: item.id },
          body: {
            filename: file.name,
            content_type: contentType,
          },
        })

      setStage("uploading")
      await uploadToPresignedPost(
        presigned.upload_url,
        presigned.fields,
        file,
        setProgress,
      )

      setStage("processing")
      await AttachmentsService.confirmAttachment({
        path: {
          id: item.id,
          attachment_id: presigned.attachment_id,
        },
      })
    },
    onSuccess: () => {
      showSuccessToast("Attachment uploaded successfully")
      queryClient.invalidateQueries({ queryKey })
    },
    onError: (err: Error) => {
      if (err instanceof AxiosError) {
        handleError.call(showErrorToast, err)
        return
      }
      showErrorToast(err.message || "Upload failed")
    },
    onSettled: () => {
      setStage("idle")
      setProgress(0)
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async (attachmentId: string) => {
      setDeletingId(attachmentId)
      await AttachmentsService.deleteAttachment({
        path: {
          id: item.id,
          attachment_id: attachmentId,
        },
      })
    },
    onSuccess: () => {
      showSuccessToast("Attachment deleted successfully")
      queryClient.invalidateQueries({ queryKey })
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () => {
      setDeletingId(null)
    },
  })

  const attachments = data?.data ?? []
  const count = data?.count ?? 0
  const isUploading = uploadMutation.isPending
  const isAtLimit = count >= MAX_PER_ITEM

  const handleFile = (file: File | undefined) => {
    if (!file || isUploading || isAtLimit) {
      return
    }
    uploadMutation.mutate(file)
  }

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ""
    handleFile(file)
  }

  const handleDragOver = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault()
    if (!isUploading && !isAtLimit) {
      setIsDragging(true)
    }
  }

  const handleDragLeave = () => {
    setIsDragging(false)
  }

  const handleDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault()
    setIsDragging(false)
    handleFile(event.dataTransfer.files?.[0])
  }

  const stageLabel =
    stage === "preparing"
      ? "Preparing upload..."
      : stage === "uploading"
        ? `Uploading to storage (${progress}%)...`
        : "Validating and generating thumbnail..."

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        setIsOpen(open)
        if (!open) {
          setIsDragging(false)
        }
      }}
    >
      <DialogTrigger asChild>
        <Button variant="ghost" size="sm" className="gap-1.5">
          <Paperclip className="size-4" />
          Attachments
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <div className="flex items-center gap-2 pr-6">
            <DialogTitle>Attachments</DialogTitle>
            <Badge variant="outline">
              {count} / {MAX_PER_ITEM}
            </Badge>
          </div>
          <DialogDescription>
            Upload images or PDFs directly to S3 storage for "{item.title}".
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-4">
          <label
            htmlFor={inputId}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            className={cn(
              "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed p-6 text-center transition-colors",
              isDragging
                ? "border-primary bg-primary/5"
                : "border-muted-foreground/25 hover:border-primary/50 hover:bg-muted/50",
              (isUploading || isAtLimit) && "pointer-events-none opacity-60",
            )}
          >
            <input
              id={inputId}
              type="file"
              accept={ACCEPTED_TYPES}
              disabled={isUploading || isAtLimit}
              onChange={handleFileChange}
              className="sr-only"
            />
            {isUploading ? (
              <>
                <Loader2 className="size-6 animate-spin text-primary" />
                <p className="text-sm font-medium">{stageLabel}</p>
                <div className="h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-muted">
                  <div
                    className="h-full bg-primary transition-all duration-150"
                    style={{
                      width: `${stage === "processing" ? 100 : progress}%`,
                    }}
                  />
                </div>
              </>
            ) : (
              <>
                <Upload className="size-6 text-muted-foreground" />
                <p className="text-sm font-medium">
                  {isAtLimit
                    ? "Attachment limit reached (20 files)"
                    : "Drop a file here or click to browse"}
                </p>
                <p className="text-xs text-muted-foreground">
                  JPEG, PNG, WebP, GIF, or PDF · up to 10 MB
                </p>
              </>
            )}
          </label>

          <div className="flex max-h-72 flex-col gap-2 overflow-y-auto pr-1">
            {isLoading ? (
              <>
                <Skeleton className="h-16 w-full rounded-lg" />
                <Skeleton className="h-16 w-full rounded-lg" />
              </>
            ) : attachments.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">
                No attachments yet
              </p>
            ) : (
              attachments.map((attachment) => (
                <AttachmentRow
                  key={attachment.id}
                  attachment={attachment}
                  isDeleting={deletingId === attachment.id}
                  onDelete={(id) => deleteMutation.mutate(id)}
                />
              ))
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
