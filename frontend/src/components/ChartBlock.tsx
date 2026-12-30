import { useEffect, useState } from 'react';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  LineChart,
  Line,
  PieChart,
  Pie,
  Cell,
  ResponsiveContainer,
} from 'recharts';
import type { ChartData } from './chartUtils';

// Color palette for charts
const COLORS = [
  '#3B82F6', '#EF4444', '#10B981', '#F59E0B', '#8B5CF6',
  '#06B6D4', '#F97316', '#84CC16', '#EC4899', '#6B7280',
];

function cssVar(name: string, fallback: string): string {
  if (typeof document === 'undefined') return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

function useChartTheme() {
  const [, setTick] = useState(0);
  useEffect(() => {
    const onTheme = () => setTick((value) => value + 1);
    window.addEventListener('gantry-theme', onTheme);
    return () => window.removeEventListener('gantry-theme', onTheme);
  }, []);
  return {
    grid: cssVar('--n-gray-700', '#374151'),
    tick: cssVar('--n-gray-400', '#9CA3AF'),
    axis: cssVar('--n-gray-500', '#6B7280'),
    tooltipBg: cssVar('--n-gray-800', '#1F2937'),
    tooltipBorder: cssVar('--n-gray-700', '#374151'),
    tooltipText: cssVar('--n-gray-100', '#F9FAFB'),
    legend: cssVar('--n-gray-300', '#D1D5DB'),
  };
}

interface ChartBlockProps {
  chartData: ChartData;
  className?: string;
}

export function ChartBlock({ chartData, className = '' }: ChartBlockProps) {
  const { type, title, xKey, yKey, data, description } = chartData;
  const chartTheme = useChartTheme();

  if (!data || data.length === 0) {
    return (
      <div className={`p-4 bg-gray-800/50 border border-gray-700 rounded-lg ${className}`}>
        <h4 className="text-sm font-medium text-gray-300 mb-2">{title}</h4>
        <p className="text-xs text-gray-500">No data available</p>
      </div>
    );
  }

  const renderChart = () => {
    switch (type) {
      case 'bar':
        return (
          <ResponsiveContainer width="100%" height={300}>
            <BarChart data={data} margin={{ top: 20, right: 30, left: 20, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={chartTheme.grid} />
              <XAxis
                dataKey={xKey}
                tick={{ fontSize: 12, fill: chartTheme.tick }}
                stroke={chartTheme.axis}
              />
              <YAxis
                tick={{ fontSize: 12, fill: chartTheme.tick }}
                stroke={chartTheme.axis}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: chartTheme.tooltipBg,
                  border: `1px solid ${chartTheme.tooltipBorder}`,
                  borderRadius: '8px',
                  color: chartTheme.tooltipText,
                }}
              />
              <Legend wrapperStyle={{ color: chartTheme.legend }} />
              <Bar
                dataKey={yKey}
                fill={COLORS[0]}
                name={yKey?.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()) || 'Value'}
              />
            </BarChart>
          </ResponsiveContainer>
        );

      case 'line':
        return (
          <ResponsiveContainer width="100%" height={300}>
            <LineChart data={data} margin={{ top: 20, right: 30, left: 20, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={chartTheme.grid} />
              <XAxis
                dataKey={xKey}
                tick={{ fontSize: 12, fill: chartTheme.tick }}
                stroke={chartTheme.axis}
              />
              <YAxis
                tick={{ fontSize: 12, fill: chartTheme.tick }}
                stroke={chartTheme.axis}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: chartTheme.tooltipBg,
                  border: `1px solid ${chartTheme.tooltipBorder}`,
                  borderRadius: '8px',
                  color: chartTheme.tooltipText,
                }}
              />
              <Legend wrapperStyle={{ color: chartTheme.legend }} />
              <Line
                type="monotone"
                dataKey={yKey}
                stroke={COLORS[0]}
                strokeWidth={2}
                dot={{ fill: COLORS[0], r: 4 }}
                name={yKey?.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()) || 'Value'}
              />
            </LineChart>
          </ResponsiveContainer>
        );

      case 'pie':
        return (
          <ResponsiveContainer width="100%" height={300}>
            <PieChart>
              <Pie
                data={data}
                dataKey={yKey}
                nameKey={xKey}
                cx="50%"
                cy="50%"
                outerRadius={100}
                label={(entry) => {
                  const row = entry as unknown as Record<string, unknown>;
                  const name = String(row[xKey || 'name'] ?? '');
                  const value = String(row[yKey || 'value'] ?? '');
                  return `${name}: ${value}`;
                }}
              >
                {data.map((_entry, index) => (
                  <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />
                ))}
              </Pie>
              <Tooltip
                contentStyle={{
                  backgroundColor: chartTheme.tooltipBg,
                  border: `1px solid ${chartTheme.tooltipBorder}`,
                  borderRadius: '8px',
                  color: chartTheme.tooltipText,
                }}
              />
              <Legend wrapperStyle={{ color: chartTheme.legend }} />
            </PieChart>
          </ResponsiveContainer>
        );

      default:
        return (
          <div className="p-4 text-center text-gray-500">
            <p>Unsupported chart type: {type}</p>
          </div>
        );
    }
  };

  return (
    <div className={`p-4 bg-gray-800/30 border border-gray-700 rounded-lg my-4 ${className}`}>
      <div className="mb-4">
        <h4 className="text-lg font-medium text-gray-200 mb-1">{title}</h4>
        {description && (
          <p className="text-sm text-gray-400">{description}</p>
        )}
      </div>

      <div className="bg-gray-900/50 rounded-lg p-3">
        {renderChart()}
      </div>

      {/* Data summary */}
      <div className="mt-3 pt-3 border-t border-gray-700">
        <p className="text-xs text-gray-500">
          {data.length} data point{data.length !== 1 ? 's' : ''}
          {xKey && yKey && ` • ${xKey} vs ${yKey}`}
        </p>
      </div>
    </div>
  );
}
