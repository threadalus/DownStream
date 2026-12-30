import { useState } from 'react';
import { initialsOf, posterHue, safeImageUrl } from './format';
import { SafeImage } from './SafeImage';

interface DetailPosterProps {
  readonly src: string | null | undefined;
  readonly title: string;
  readonly titleId: number;
}

export function DetailPoster({ src, title, titleId }: DetailPosterProps) {
  const [failedSrc, setFailedSrc] = useState<string>();
  const poster = safeImageUrl(src);

  return (
    <div className="detail-poster">
      {poster && poster !== failedSrc ? (
        <SafeImage
          src={poster}
          alt={`${title} poster`}
          onError={() => {
            setFailedSrc(poster);
          }}
        />
      ) : (
        <div className="detail-poster-faux" data-hue={posterHue(titleId)} aria-hidden="true">
          {initialsOf(title)}
        </div>
      )}
    </div>
  );
}
