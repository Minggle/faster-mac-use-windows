class FasterMacUse < Formula
  include Language::Python::Virtualenv

  desc "Background browser and native macOS automation for AI agents"
  homepage "https://clifan.com/faster-mac-use/"
  url "https://files.pythonhosted.org/packages/ab/65/f7e7b57c43f585f03ba6267fff598d7e1419af64a6aa7d69953db60b7293/faster_mac_use-1.0.0.tar.gz"
  sha256 "00e3eb2024b271c824e555f95d9f3ab93c3d1e01017647264bf1bebc26103490"
  license "AGPL-3.0-only"
  revision 1
  head "https://github.com/lifan-builds/faster-mac-use.git", branch: "main"

  depends_on :macos
  depends_on "python@3.12"

  resource "greenlet" do
    url "https://files.pythonhosted.org/packages/72/18/3fc6d951466ae9a2a688edcddde3b2e388da0a8244e0caf7117bbeb0eb95/greenlet-3.5.6-cp312-cp312-macosx_11_0_universal2.whl", using: :nounzip
    sha256 "a5876d0a60355af98d535c47f6cd6eb0f8a432396dab26845d380b92f8412422"
  end

  resource "playwright" do
    url "https://files.pythonhosted.org/packages/36/7e/4eee7678222104cddbc09582ac639675edac6247537554a8356ca52a08e3/playwright-1.66.0-py3-none-macosx_11_0_universal2.whl", using: :nounzip
    sha256 "48746d5da5a39902c83afb07e0cb800ce056cfcfeccf184f828114202f0e0594"
  end

  resource "pyyaml" do
    if Hardware::CPU.arm?
      url "https://files.pythonhosted.org/packages/c7/30/efaabf2d135d11f32cbd4752f3b7df0d592894ee3ca252bbba013a7d5891/pyyaml-6.0.4-cp312-cp312-macosx_11_0_arm64.whl", using: :nounzip
      sha256 "4d30c2f186612bd2f9f07c08a4c96721af59cfc8da3ec7cb27dfa2834e8bb019"
    else
      url "https://files.pythonhosted.org/packages/86/df/5aec8a8c65e4c11fab31b55d53029d8013e5ccfcf409c20f8175e3e267c7/pyyaml-6.0.4-cp312-cp312-macosx_10_15_x86_64.whl", using: :nounzip
      sha256 "1088ad740f50c13178dad16fbc2fa1f634c791d42c7009fdb390e38e5b90b788"
    end
  end

  def install
    system "swiftc", "-O", "src/fmu/native/fmu_ax.swift", "-o", "fmu-ax"
    bin.install "fmu-ax"
    venv = virtualenv_create(libexec, "python3.12")
    resources.each do |wheel|
      wheel.stage { venv.pip_install Pathname.pwd/wheel.downloader.basename }
    end
    venv.pip_install_and_link buildpath
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/fmu --version")
    assert_match "fmu doctor", shell_output("#{bin}/faster-mac-use --help")
    system bin/"fmu", "setup", "--all", "--home", testpath
    assert_path_exists testpath/".fmu/extension/manifest.json"
    ENV["FMU_HOME"] = testpath/".fmu"
    (testpath/".fmu/sites/api.example.com.yaml").write <<~YAML
      site: api-example-com
      domain: api.example.com
      actions:
        custom: {side_effect: read}
    YAML
    assert_match "custom", shell_output("#{bin}/fmu site show api-example-com --json")
  end
end
