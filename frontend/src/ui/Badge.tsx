export interface BadgeProps {
  count: number | null | undefined;
  className?: string;
}

export function Badge({ count, className }: BadgeProps) {
  if (!count || count <= 0) {
    return null;
  }
  const classes = className ? `dot num ${className}` : 'dot num';
  return (
    <span className={classes} aria-hidden="true">
      {' '}
      {count}
    </span>
  );
}
