class FasterMacUse < Formula
  include Language::Python::Virtualenv

  desc "Background browser and native macOS automation for AI agents"
  homepage "https://clifan.com/faster-mac-use/"
  url "https://files.pythonhosted.org/packages/27/a2/1b9c1f677498bcd3315ff969174f2765bcb508f064af1f57c819ce662e61/faster_mac_use-1.0.2.tar.gz"
  sha256 "e760d5de8809321989da4e09dc8a5cfaa2b69ab0d5e9adf7a52b7e9d9a2742a5"
  license "AGPL-3.0-only"
  head "https://github.com/lifan-builds/faster-mac-use.git", branch: "main"

  depends_on :macos
  depends_on "python@3.12"

  resource "greenlet" do
    url "https://files.pythonhosted.org/packages/72/18/3fc6d951466ae9a2a688edcddde3b2e388da0a8244e0caf7117bbeb0eb95/greenlet-3.5.6-cp312-cp312-macosx_11_0_universal2.whl", using: :nounzip
    sha256 "a5876d0a60355af98d535c47f6cd6eb0f8a432396dab26845d380b92f8412422"
  end

  resource "idna" do
    url "https://files.pythonhosted.org/packages/30/a7/caf58945e4b58d65a2e1600a58874c054186ed409c4ea39de423a0862dcb/idna-3.22-py3-none-any.whl", using: :nounzip
    sha256 "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4"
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
    system libexec/"bin/python", "-c", <<~PYTHON
      from fmu.autofill_extract import normalize_target_origin
      assert normalize_target_origin("https://faß.example") == "https://xn--fa-hia.example"
    PYTHON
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
