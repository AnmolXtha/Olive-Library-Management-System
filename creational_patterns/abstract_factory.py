class WindowsButton:
    def render(self):
        return "Rendering Windows Button"

class MacOSButton:
    def render(self):
        return "Rendering MacOS Button"

class WindowsMacButton:
    def __init__(self, label):
        self.label = label

    def click(self):
        return f"{self.label} clicked"


class GUIFactory:
    @staticmethod
    def get_factory(platform):
        if platform.lower() == "windows":
            return WindowsFactory()
        if platform.lower() == "mac":
            return MacFactory()
        raise ValueError("Invalid platform")

    def create_button(self):
        raise NotImplementedError

class WindowsFactory(GUIFactory):
    def get_button(self):
        return WindowsButton()

    def create_button(self):
        return WindowsMacButton("Windows")

class MacFactory(GUIFactory):
    def get_button(self):
        return MacOSButton()

    def create_button(self):
        return WindowsMacButton("Mac")
