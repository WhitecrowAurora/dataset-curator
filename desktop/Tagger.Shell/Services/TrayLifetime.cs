using System.Drawing;
using System.Windows;
using System.Windows.Controls;
using Forms = System.Windows.Forms;

namespace Tagger.Shell.Services;

/// <summary>仅负责窗口与托盘，不介入任务或后端生命周期。</summary>
internal sealed class TrayLifetime : IDisposable
{
    private readonly Window _window;
    private readonly Action _exit;
    private Forms.NotifyIcon? _icon;
    private WindowState _restoreState = WindowState.Normal;

    public TrayLifetime(Window window, Action exit) { _window = window; _exit = exit; }

    public void Hide()
    {
        if (_icon is null)
        {
            var menu = new Forms.ContextMenuStrip();
            menu.Items.Add("打开 lulynx 打标器", null, (_, _) => _window.Dispatcher.Invoke(Restore));
            menu.Items.Add("退出", null, (_, _) => _window.Dispatcher.Invoke(_exit));
            _icon = new Forms.NotifyIcon { Text = "lulynx 打标器 · 后台运行", Icon = SystemIcons.Application, ContextMenuStrip = menu };
            _icon.DoubleClick += (_, _) => _window.Dispatcher.Invoke(Restore);
        }
        if (_window.WindowState != WindowState.Minimized) _restoreState = _window.WindowState;
        _icon.Visible = true;
        _window.Hide();
    }

    public void Restore()
    {
        _window.Show(); _window.WindowState = _restoreState; _window.Activate();
        if (_icon is not null) _icon.Visible = false;
    }

    public void Dispose()
    {
        if (_icon is null) return;
        _icon.Visible = false; _icon.ContextMenuStrip?.Dispose(); _icon.Dispose(); _icon = null;
    }

    public static string Choose(Window owner, bool running)
    {
        var dialog = new Window {
            Owner = owner, Title = "关闭 lulynx 打标器", Width = 460, SizeToContent = SizeToContent.Height,
            ResizeMode = ResizeMode.NoResize, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            ShowInTaskbar = false, Background = (System.Windows.Media.Brush)owner.FindResource("BgBrush")
        };
        var body = new StackPanel { Margin = new Thickness(24) };
        body.Children.Add(new TextBlock { Text = "退出，还是继续在后台运行？", FontSize = 18,
            Foreground = (System.Windows.Media.Brush)owner.FindResource("TextBrush") });
        body.Children.Add(new TextBlock { Margin = new Thickness(0, 12, 0, 20), TextWrapping = TextWrapping.Wrap,
            Foreground = (System.Windows.Media.Brush)owner.FindResource("MutedBrush"),
            Text = running ? "当前仍有任务。最小化到托盘会继续运行；退出将停止本地服务，已完成的产物保留。" : "最小化到托盘会保留本地服务，可双击托盘图标恢复窗口。退出会停止本地服务。" });
        var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        var result = "cancel";
        foreach (var (value, text) in new[] { ("cancel", "取消"), ("tray", "最小化到托盘"), ("exit", "退出") })
        {
            var button = new Button { Content = text, Margin = new Thickness(6, 0, 0, 0),
                Style = (Style)owner.FindResource(value == "tray" ? "PrimaryButton" : "BaseButton"),
                IsDefault = value == "tray", IsCancel = value == "cancel" };
            button.Click += (_, _) => { result = value; dialog.Close(); };
            buttons.Children.Add(button);
        }
        body.Children.Add(buttons); dialog.Content = body; dialog.ShowDialog(); return result;
    }
}
