import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { PhotoProvider, PhotoView } from 'react-photo-view';
import { backendClient } from '@/app/infra/http';
import { isUploadedScheduleImage, scheduleImageSrc } from './helpers';

function ScheduleImageThumb({ value }: { value: string }) {
  const { t } = useTranslation();
  const uploaded = isUploadedScheduleImage(value);
  const [src, setSrc] = useState(uploaded ? '' : scheduleImageSrc(value));
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!uploaded) {
      setSrc(scheduleImageSrc(value));
      setFailed(false);
      return;
    }
    let disposed = false;
    let objectUrl = '';
    setSrc('');
    setFailed(false);
    void backendClient
      .downloadFile(scheduleImageSrc(value))
      .then((response) => {
        objectUrl = URL.createObjectURL(response.data);
        if (disposed) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        setSrc(objectUrl);
      })
      .catch(() => {
        if (!disposed) setFailed(true);
      });
    return () => {
      disposed = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [uploaded, value]);

  if (failed) {
    return (
      <span className="text-xs text-muted-foreground">
        {t('schedules.imagePreviewFailed')}
      </span>
    );
  }
  if (!src) {
    return (
      <span className="text-xs text-muted-foreground">
        {t('schedules.imagePreviewLoading')}
      </span>
    );
  }
  return (
    <PhotoView src={src}>
      <img
        src={src}
        alt=""
        data-testid="schedule-image"
        className="max-h-24 max-w-xs cursor-pointer rounded-md hover:opacity-90"
        onError={() => setFailed(true)}
      />
    </PhotoView>
  );
}

/** Thumbnails for a bot_message task, in send order. */
export default function ScheduleImages({ images }: { images: string[] }) {
  const visible = images.map((item) => item.trim()).filter(Boolean);
  if (!visible.length) return null;
  return (
    <PhotoProvider>
      <div className="mt-2 flex flex-wrap gap-2">
        {visible.map((value, index) => (
          <ScheduleImageThumb key={`${value}-${index}`} value={value} />
        ))}
      </div>
    </PhotoProvider>
  );
}
