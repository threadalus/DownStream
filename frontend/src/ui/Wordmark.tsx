export interface WordmarkProps {
  className?: string;
}

export function Wordmark({ className }: WordmarkProps) {
  const classes = className ? `wordmark ${className}` : 'wordmark';
  return <span className={classes} role="img" aria-label="DownStream" />;
}
