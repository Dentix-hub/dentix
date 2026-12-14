
const Card = ({ children, className = '', title, subtitle, actions }) => {
    return (
        <div className={`bg-surface border border-border rounded-card shadow-low overflow-hidden ${className}`}>
            {(title || actions) && (
                <div className="px-6 py-4 border-b border-border flex justify-between items-center bg-surface-subtle">
                    <div>
                        {title && <h3 className="text-lg font-bold text-text-primary">{title}</h3>}
                        {subtitle && <p className="text-sm text-text-secondary mt-1">{subtitle}</p>}
                    </div>
                    {actions && <div className="flex items-center gap-2">{actions}</div>}
                </div>
            )}
            <div className="p-4 sm:p-6">
                {children}
            </div>
        </div>
    );
};

export default Card;
