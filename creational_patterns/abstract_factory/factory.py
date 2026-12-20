class WindowsButton:
    def click(self):
        return "Windows Button clicked"


class MacButton:
    def click(self):
        return "Mac Button clicked"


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
    def create_button(self):
        return WindowsButton()


class MacFactory(GUIFactory):
    def create_button(self):
        return MacButton()
